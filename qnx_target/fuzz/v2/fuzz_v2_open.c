/*
 * libFuzzer harness: v2 frame authentication + stateless receive checks (CONTRACT §3.3-§3.9).
 *
 * Input: sel:u8 then the frame. sel%5+1 = expected msg_type; sel bit3 = "fix the header"
 * (magic/version/type/n_joints/robot), sel bit4 = "re-seal with the right key" (a sender that
 * holds the key), so the fuzzer reaches the checks behind the MAC.
 *
 * Today (no qnx-core v2 code on mega-cook) this fuzzes the contract reference (TEST DOUBLE,
 * contract §10.3) for self-consistency only:
 *   V2REF-SEAL    an accepted frame does not re-seal to the identical tag
 *   V2REF-MACBIT  flipping any single bit of an accepted frame is still accepted (MAC coverage)
 * When built with AEGIS_HAVE_V2_CORE=1 it additionally diffs qnx-core's real aegis_v2_open():
 *   V2-DIFF       real and reference disagree on accept/reject
 */
#include "../common/fuzz_common.h"
#include "ref/aegis_v2_ref.h"
#include "real_adapter.h"

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    if (size < 2) return 0;
    const uint8_t sel = data[0];
    const uint8_t type = (uint8_t)(sel % 5u + 1u);
    static const uint8_t key_index[6] = {0, 1, 3, 4, 5, 6}; /* receiving side's key for each type */
    uint8_t key[32];
    for (int j = 0; j < 32; ++j) key[j] = (uint8_t)((32 * key_index[type] + j) & 0xff);

    uint8_t fr[1024];
    size_t len = size - 1 < sizeof(fr) ? size - 1 : sizeof(fr);
    memcpy(fr, data + 1, len);
    if ((sel & 8u) && len >= 32) {
        uint32_t m = REF_V2_MAGIC;
        memcpy(fr, &m, 4);
        fr[4] = 2; fr[5] = type; fr[6] = 7; fr[7] = 2;
    }
    if ((sel & 16u) && len > 16) ref_v2_seal(key, fr, len);

    ref_reason_t r = ref_v2_open(type, key, fr, len, 7, 2);
    if (r == REF_OK) {
        uint8_t tag[16];
        ref_v2_mac(key, fr, len, tag);
        if (memcmp(tag, fr + len - 16, 16) != 0) AEGIS_ORACLE("V2REF-SEAL", "accepted frame re-seals differently");
        size_t bit = (size_t)(sel * 131u + len) % (len * 8);
        fr[bit / 8] ^= (uint8_t)(1u << (bit % 8));
        if (ref_v2_open(type, key, fr, len, 7, 2) == REF_OK)
            AEGIS_ORACLE("V2REF-MACBIT", "single bit flip at bit %zu still accepted", bit);
        fr[bit / 8] ^= (uint8_t)(1u << (bit % 8));
    }
#if AEGIS_FUZZ_DIFF
    int real_ok = real_v2_open_ok(type, key, fr, len);
    if (real_ok != (r == REF_OK))
        AEGIS_ORACLE("V2-DIFF", "type %u len %zu: real %s, reference %s", type, len, real_ok ? "accepts" : "rejects",
                     ref_reason_name(r));
#endif
    return 0;
}
