/* Analytic Lanczos4 sampler, not a Siril/OpenCV equivalence implementation.
 * ABI v1. No allocation, mutable globals, clipping, threading, or WCS work.
 * Caller owns source/mask identity and chunk cancellation (<=64 output rows).
 */
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <math.h>
#include <float.h>
#include <limits.h>

/* Return codes: 0 success; 1 arguments; 2 malformed visited domain;
 * 3 nonfinite fully-supported SCI; 4 kernel; 5 overflow/nonfinite result.
 * On failure outputs may contain a partial chunk: caller MUST discard it.
 */
static float read_f32(const uint8_t *p, int big_endian) {
    uint32_t bits;
    if (big_endian)
        bits = ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
               ((uint32_t)p[2] << 8) | (uint32_t)p[3];
    else
        bits = ((uint32_t)p[3] << 24) | ((uint32_t)p[2] << 16) |
               ((uint32_t)p[1] << 8) | (uint32_t)p[0];
    float value;
    memcpy(&value, &bits, sizeof value);
    return value;
}

static int weights(double fraction, double w[8]) {
    const double pi = 3.141592653589793238462643383279502884;
    double sum = 0.0;
    for (int j = 0; j < 8; ++j) {
        double t = fraction + 3.0 - (double)j;
        if (t == 0.0) w[j] = 1.0;
        else if (fabs(t) >= 4.0) w[j] = 0.0;
        else w[j] = (sin(pi*t)/(pi*t)) * (sin(pi*t/4.0)/(pi*t/4.0));
        sum += w[j];
    }
    if (!isfinite(sum) || sum == 0.0) return 0;
    for (int j = 0; j < 8; ++j) w[j] /= sum;
    return 1;
}

int af_lanczos4_f32_v1(const uint8_t *source, size_t source_nbytes,
                      const uint8_t *domain, size_t domain_nbytes,
                      size_t height, size_t width, int big_endian,
                      const double *x, const double *y, size_t count,
                      float *output, uint8_t *valid, size_t *bad_index) {
    if (bad_index) *bad_index = SIZE_MAX;
    if (sizeof(float) != 4 || FLT_RADIX != 2 || FLT_MANT_DIG != 24 ||
        sizeof(double) != 8 || DBL_MANT_DIG != 53 ||
        !height || !width || width > SIZE_MAX/height ||
        height*width > SIZE_MAX/4 ||
        source_nbytes != height*width*4 || domain_nbytes != height*width ||
        (big_endian != 0 && big_endian != 1) || !source || !domain ||
        (count && (!x || !y || !output || !valid)) || !bad_index ||
        count > SIZE_MAX/sizeof(float) || count > SIZE_MAX/sizeof(double)) return 1;
    if (count) { memset(output, 0, count*sizeof(float)); memset(valid, 0, count); }
    for (size_t i = 0; i < count; ++i) {
        const double xx=x[i], yy=y[i];
        if (!isfinite(xx) || !isfinite(yy)) continue;
        const double fx=floor(xx), fy=floor(yy);
        /* Check before conversion, preventing undefined float->integer casts. */
        if (fx < 3.0 || fy < 3.0 || fx >= (double)width-4.0 || fy >= (double)height-4.0)
            continue;
        const size_t ix=(size_t)fx, iy=(size_t)fy;
        int supported=1;
        for (size_t dy=0; dy<8; ++dy) {
            size_t offset=(iy-3+dy)*width + ix-3;
            for (size_t dx=0; dx<8; ++dx) {
                uint8_t m=domain[offset+dx];
                if (m > 1) { *bad_index=i; return 2; }
                if (m == 0) supported=0;
            }
        }
        if (!supported) continue;
        double donors[64];
        /* Even zero-weight neighbors must be finite within a fully valid kernel. */
        for (size_t dy=0; dy<8; ++dy) {
            size_t offset=(iy-3+dy)*width + ix-3;
            for (size_t dx=0; dx<8; ++dx) {
                donors[dy*8+dx]=(double)read_f32(source+4*(offset+dx),big_endian);
                if (!isfinite(donors[dy*8+dx])) {
                    *bad_index=i; return 3;
                }
            }
        }
        if (xx == fx && yy == fy) {
            /* Exact identity includes negative zero and all finite F32 bits. */
            output[i]=read_f32(source+4*(iy*width+ix),big_endian);
            valid[i]=1;
            continue;
        }
        double wx[8],wy[8];
        if (!weights(xx-fx,wx) || !weights(yy-fy,wy)) { *bad_index=i; return 4; }
        double total=0.0;
        for (size_t dy=0; dy<8; ++dy) {
            double row=0.0;
            for (size_t dx=0; dx<8; ++dx)
                row += wx[dx]*donors[dy*8+dx];
            total += wy[dy]*row;
        }
        if (!isfinite(total) || total > (double)FLT_MAX || total < -(double)FLT_MAX) {
            *bad_index=i; return 5;
        }
        float value=(float)total;
        if (!isfinite(value)) { *bad_index=i; return 5; }
        output[i]=value;
        valid[i]=1;
    }
    return 0;
}
