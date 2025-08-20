#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

void signal_downmix_and_resample(const int16_t *stereo_in, size_t in_samples, int in_rate,
                                 int16_t *out_mono16k, size_t *out_samples);

void signal_apply_agc(int16_t *mono, size_t samples);
void signal_declick(int16_t *mono, size_t samples);
void signal_dc_block(int16_t *mono, size_t samples);

bool signal_vad_webrtc(const int16_t *mono, size_t samples);

// Resample both channels from 48k stereo -> two 16k mono streams
void signal_resample_stereo48k_to_mono16k(const int16_t *stereo_in, size_t in_samples,
                                          int16_t *out_left16k, int16_t *out_right16k,
                                          size_t *out_samples);
