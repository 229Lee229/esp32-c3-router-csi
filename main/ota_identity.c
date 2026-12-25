#include "ota_identity.h"

#include <ctype.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "esp_random.h"
#include "mbedtls/ecp.h"
#include "mbedtls/pk.h"
#include "mbedtls/platform_util.h"
#include "mbedtls/sha256.h"
#include "mbedtls/x509_crt.h"
#include "nvs.h"

#define IDENTITY_NAMESPACE "ota_identity"
#define IDENTITY_KEY       "identity_v1"
#define DNS_NAME           "esp32c3.local"

// One versioned NVS value keeps the certificate, private key and token together.
typedef struct {
    uint16_t cert_len;
    uint16_t key_len;
    uint8_t token[16];
    uint8_t der[];  // certificate followed by the private key
} identity_record_t;

static int random_bytes(void *ctx, unsigned char *buf, size_t len)
{
    (void)ctx;
    esp_fill_random(buf, len);
    return 0;
}

static void hex_string(char *dst, const uint8_t *src, size_t len)
{
    static const char digits[] = "0123456789ABCDEF";
    for (size_t i = 0; i < len; ++i) {
        dst[2 * i] = digits[src[i] >> 4];
        dst[2 * i + 1] = digits[src[i] & 15];
    }
    dst[2 * len] = '\0';
}

static esp_err_t generate_certificate(ota_identity_t *out)
{
    esp_err_t err = ESP_FAIL;
    mbedtls_pk_context key;
    mbedtls_x509write_cert crt;
    mbedtls_pk_init(&key);
    mbedtls_x509write_crt_init(&crt);
    if (mbedtls_pk_setup(&key, mbedtls_pk_info_from_type(MBEDTLS_PK_ECKEY)) != 0 ||
        mbedtls_ecp_gen_key(MBEDTLS_ECP_DP_SECP256R1, mbedtls_pk_ec(key),
                            random_bytes, NULL) != 0) {
        goto done;
    }

    unsigned char serial[16];
    esp_fill_random(serial, sizeof(serial));
    serial[0] = (serial[0] & 0x7f) | 1;  // Positive, nonzero X.509 serial.
    unsigned char dns[] = DNS_NAME;
    mbedtls_x509_san_list san = {
        .node.type = MBEDTLS_X509_SAN_DNS_NAME,
        .node.san.unstructured_name = {.p = dns, .len = sizeof(dns) - 1},
    };
    mbedtls_x509write_crt_set_version(&crt, MBEDTLS_X509_CRT_VERSION_3);
    mbedtls_x509write_crt_set_md_alg(&crt, MBEDTLS_MD_SHA256);
    mbedtls_x509write_crt_set_subject_key(&crt, &key);
    mbedtls_x509write_crt_set_issuer_key(&crt, &key);
    // The unit may have no wall clock or internet access at first boot.
    if (mbedtls_x509write_crt_set_serial_raw(&crt, serial, sizeof(serial)) != 0 ||
        mbedtls_x509write_crt_set_subject_name(&crt, "CN=" DNS_NAME) != 0 ||
        mbedtls_x509write_crt_set_issuer_name(&crt, "CN=" DNS_NAME) != 0 ||
        mbedtls_x509write_crt_set_validity(&crt, "20240101000000", "20451231235959") != 0 ||
        mbedtls_x509write_crt_set_basic_constraints(&crt, 0, -1) != 0 ||
        mbedtls_x509write_crt_set_key_usage(&crt, MBEDTLS_X509_KU_DIGITAL_SIGNATURE) != 0 ||
        mbedtls_x509write_crt_set_subject_alternative_name(&crt, &san) != 0) {
        goto done;
    }

    // Both mbedTLS DER writers fill their buffers from the end.
    int n = mbedtls_x509write_crt_der(&crt, out->cert, sizeof(out->cert), random_bytes, NULL);
    if (n <= 0) {
        goto done;
    }
    out->cert_len = (size_t)n;
    memmove(out->cert, out->cert + sizeof(out->cert) - out->cert_len, out->cert_len);
    n = mbedtls_pk_write_key_der(&key, out->key, sizeof(out->key));
    if (n <= 0) {
        goto done;
    }
    out->key_len = (size_t)n;
    memmove(out->key, out->key + sizeof(out->key) - out->key_len, out->key_len);
    mbedtls_platform_zeroize(out->key + out->key_len, sizeof(out->key) - out->key_len);
    err = ESP_OK;

done:
    mbedtls_x509write_crt_free(&crt);
    mbedtls_pk_free(&key);
    return err;
}

static esp_err_t load_record(ota_identity_t *out, const identity_record_t *r, size_t len)
{
    if (len < sizeof(*r) || !r->cert_len || r->cert_len > sizeof(out->cert) ||
        !r->key_len || r->key_len > sizeof(out->key) ||
        len != sizeof(*r) + r->cert_len + r->key_len) {
        return ESP_ERR_INVALID_SIZE;
    }
    out->cert_len = r->cert_len;
    out->key_len = r->key_len;
    memcpy(out->cert, r->der, out->cert_len);
    memcpy(out->key, r->der + out->cert_len, out->key_len);

    mbedtls_x509_crt *crt = calloc(1, sizeof(*crt));
    if (!crt) {
        return ESP_ERR_NO_MEM;
    }
    mbedtls_pk_context key;
    mbedtls_pk_init(&key);
    mbedtls_x509_crt_init(crt);
    int rc = mbedtls_x509_crt_parse_der_nocopy(crt, out->cert, out->cert_len);
    if (rc == 0) {
        rc = mbedtls_pk_parse_key(&key, out->key, out->key_len, NULL, 0, random_bytes, NULL);
    }
    if (rc == 0) {
        rc = mbedtls_pk_check_pair(&crt->pk, &key, random_bytes, NULL);
    }
    mbedtls_pk_free(&key);
    mbedtls_x509_crt_free(crt);
    free(crt);
    return rc == 0 ? ESP_OK : ESP_ERR_INVALID_STATE;
}

esp_err_t ota_identity_load(ota_identity_t *out)
{
    if (!out) {
        return ESP_ERR_INVALID_ARG;
    }
    memset(out, 0, sizeof(*out));
    nvs_handle_t handle;
    esp_err_t err = nvs_open(IDENTITY_NAMESPACE, NVS_READWRITE, &handle);
    if (err != ESP_OK) {
        return err;
    }
    const size_t capacity = sizeof(identity_record_t) + sizeof(out->cert) + sizeof(out->key);
    identity_record_t *r = malloc(capacity);
    if (!r) {
        nvs_close(handle);
        return ESP_ERR_NO_MEM;
    }
    size_t len = capacity;
    err = nvs_get_blob(handle, IDENTITY_KEY, r, &len);
    if (err == ESP_OK) {
        err = load_record(out, r, len);
    } else if (err == ESP_ERR_NVS_NOT_FOUND) {
        // Never rotate an existing identity in response to a read or parse error.
        err = generate_certificate(out);
        if (err == ESP_OK) {
            esp_fill_random(r->token, sizeof(r->token));
            r->cert_len = out->cert_len;
            r->key_len = out->key_len;
            memcpy(r->der, out->cert, out->cert_len);
            memcpy(r->der + out->cert_len, out->key, out->key_len);
            len = sizeof(*r) + out->cert_len + out->key_len;
            err = nvs_set_blob(handle, IDENTITY_KEY, r, len);
            if (err == ESP_OK) {
                err = nvs_commit(handle);
            }
        }
    }
    nvs_close(handle);

    if (err == ESP_OK) {
        unsigned char digest[32];
        if (mbedtls_sha256(out->cert, out->cert_len, digest, 0) != 0) {
            err = ESP_FAIL;
        } else {
            hex_string(out->fingerprint, digest, sizeof(digest));
            hex_string(out->token, r->token, sizeof(r->token));
            for (size_t i = 0; i < sizeof(out->token) - 1; ++i) {
                out->token[i] = (char)tolower((unsigned char)out->token[i]);
            }
        }
    }
    mbedtls_platform_zeroize(r, capacity);
    free(r);
    if (err != ESP_OK) {
        mbedtls_platform_zeroize(out, sizeof(*out));
    }
    return err;
}
