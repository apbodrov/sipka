#include "signal_proc.h"
#include <math.h>
#include <string.h>
#include <stdlib.h>
#include <stdint.h>

// Decimate by 3 from 48k -> 16k using a 31-tap lowpass (Hamming windowed sinc)
static const float fir_lp31[31] = {
    -0.0041f,-0.0051f,-0.0061f,-0.0067f,-0.0067f,-0.0058f,-0.0036f, 0.0000f,
     0.0054f, 0.0124f, 0.0204f, 0.0287f, 0.0363f, 0.0424f, 0.0463f, 0.0476f,
     0.0463f, 0.0424f, 0.0363f, 0.0287f, 0.0204f, 0.0124f, 0.0054f, 0.0000f,
    -0.0036f,-0.0058f,-0.0067f,-0.0067f,-0.0061f,-0.0051f,-0.0041f
};

void signal_downmix_and_resample(const int16_t *stereo_in, size_t in_samples, int in_rate,
                                 int16_t *out_mono16k, size_t *out_samples)
{
    (void)in_rate;
    // in_samples is total samples across both channels; stereo interleaved
    size_t frames = in_samples / 2;
    // take LEFT channel only (right may be floating and noisy)
    // lowpass + decimate by 3 using 31-tap filter
    size_t out_len = 0;
    for (size_t i = 15; i + 15 < frames; i += 3) {
        float acc = 0.0f;
        for (int k = -15; k <= 15; ++k) {
            acc += fir_lp31[k+15] * (float)stereo_in[2*(i + (size_t)k)];
        }
        int32_t v = (int32_t)lrintf(acc);
        if (v > 32767) v = 32767; else if (v < -32768) v = -32768;
        out_mono16k[out_len++] = (int16_t)v;
    }
    // DC blocker (y[n] = x[n] - x[n-1] + a*y[n-1])
    static float dc_prev_x = 0.0f;
    static float dc_prev_y = 0.0f;
    const float a = 0.999f;
    for (size_t i = 0; i < out_len; ++i) {
        float x = (float)out_mono16k[i];
        float y = x - dc_prev_x + a * dc_prev_y;
        dc_prev_x = x;
        dc_prev_y = y;
        int32_t vi = (int32_t)lrintf(y);
        if (vi > 32767) vi = 32767; else if (vi < -32768) vi = -32768;
        out_mono16k[i] = (int16_t)vi;
    }
    *out_samples = out_len;
}

void signal_apply_agc(int16_t *mono, size_t samples)
{
    // Target peak about -18 dBFS (~0.12 full scale)
    int16_t peak = 1;
    for (size_t i = 0; i < samples; ++i) {
        int16_t v = mono[i];
        int16_t a = v < 0 ? -v : v;
        if (a > peak) peak = a;
    }
    // Disable hard noise gate for diagnostics; keep even very quiet frames
    // (peak threshold removed to avoid chopping quiet audio)
    // push level higher (target ~ -10 dBFS), but cap gain to avoid pumping
    float target = 32768.0f * 0.32f;
    float gain = (float)target / (float)peak;
    if (gain > 4.5f) gain = 4.5f; // limit
    for (size_t i = 0; i < samples; ++i) {
        float vf = (float)mono[i] * gain;
        // soft limiter to reduce clipping
        float av = fabsf(vf);
        const float lim_start = 0.85f * 32767.0f; // start compressing above -1.4 dBFS
        if (av > lim_start) {
            float over = av - lim_start;
            vf = copysignf(lim_start + over * 0.3f, vf);
        }
        int32_t v = (int32_t)lrintf(vf);
        if (v > 32767) {
            v = 32767;
        } else if (v < -32768) {
            v = -32768;
        }
        mono[i] = (int16_t)v;
    }
}

// Conditional de-click: replace only strong outliers by median of neighbors
static inline int16_t median3(int16_t a, int16_t b, int16_t c)
{
    if ((a > b) != (a > c)) return a;
    if ((b > a) != (b > c)) return b;
    return c;
}

void signal_declick(int16_t *mono, size_t samples)
{
    if (samples < 3) return;
    const int32_t static_threshold = 1000; // catch smaller spikes (~-30 dBFS)
    for (size_t i = 1; i + 1 < samples; ++i) {
        int16_t prev = mono[i-1];
        int16_t curr = mono[i];
        int16_t next = mono[i+1];
        int32_t a_prev = prev < 0 ? -prev : prev;
        int32_t a_next = next < 0 ? -next : next;
        int32_t a_curr = curr < 0 ? -curr : curr;
        int32_t neigh = (a_prev + a_next) / 2;
        if (a_curr > static_threshold && a_curr > (neigh * 2)) {
            mono[i] = median3(prev, curr, next);
        }
    }
}

// DC blocker: y[n] = x[n] - x[n-1] + a*y[n-1]
void signal_dc_block(int16_t *mono, size_t samples)
{
    static float prev_x = 0.0f;
    static float prev_y = 0.0f;
    const float a = 0.995f;
    for (size_t i = 0; i < samples; ++i) {
        float x = (float)mono[i];
        float y = x - prev_x + a * prev_y;
        prev_x = x;
        prev_y = y;
        int32_t vi = (int32_t)lrintf(y);
        if (vi > 32767) vi = 32767; else if (vi < -32768) vi = -32768;
        mono[i] = (int16_t)vi;
    }
}

bool signal_vad_webrtc(const int16_t *mono, size_t samples)
{
    // Simple energy threshold (lowered)
    double sum = 0.0;
    for (size_t i = 0; i < samples; ++i) { double v = mono[i]; sum += v*v; }
    double rms = sqrt(sum / (double)samples);
    return rms > 120.0;
}

void signal_resample_stereo48k_to_mono16k(const int16_t *stereo_in, size_t in_samples,
                                          int16_t *out_left16k, int16_t *out_right16k,
                                          size_t *out_samples)
{
    size_t frames = in_samples / 2;
    size_t out_len = 0;
    for (size_t i = 15; i + 15 < frames; i += 3) {
        float accl = 0.0f, accr = 0.0f;
        for (int k = -15; k <= 15; ++k) {
            accl += fir_lp31[k+15] * (float)stereo_in[2*(i + (size_t)k)];
            accr += fir_lp31[k+15] * (float)stereo_in[2*(i + (size_t)k) + 1];
        }
        int32_t vl = (int32_t)lrintf(accl);
        int32_t vr = (int32_t)lrintf(accr);
        if (vl > 32767) vl = 32767; else if (vl < -32768) vl = -32768;
        if (vr > 32767) vr = 32767; else if (vr < -32768) vr = -32768;
        out_left16k[out_len] = (int16_t)vl;
        out_right16k[out_len] = (int16_t)vr;
        out_len++;
    }
    *out_samples = out_len;
}
