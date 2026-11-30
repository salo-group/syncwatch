/* SPDX-License-Identifier: Apache-2.0 */
#include <strings.h>
#ifdef _WIN32
#include <winsock2.h>
/* Match vlc_fixups.h for the thread header used by this standalone build. */
int poll(struct pollfd *, unsigned, int);
#endif
#include <vlc_common.h>
#include <vlc_block.h>
#include <vlc_plugin.h>
#include <vlc_demux.h>
#include <vlc_es_out.h>
#include <vlc_stream.h>
#include <stdatomic.h>
#include <string.h>
#include "subtitle_preroll_probe/clock_samples.h"
#include "subtitle_preroll_probe/memory.h"

/* Reuse the native verifier's restricted loader for the specified SDK. */
#ifdef _WIN32
#include <vlc/libvlc.h>
#include "owned_libraries.h"

__declspec(dllexport) int sw_subtitle_probe_load_runtime(void) {
    /* VLC can release D3D11 while its worker code still exits. Keep the
     * system runtime mapped through the lifetime of this probe process. */
    static HMODULE direct3d;
    if (!direct3d)
        direct3d = LoadLibraryExW(L"d3d11.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    return direct3d && load_owned_dependencies();
}

__declspec(dllexport) void sw_subtitle_probe_release_runtime(void) {
    release_owned_dependencies();
}
#endif

/* This module checks the two authored tracks in the native verifier. */
static atomic_uint applied_state;
static atomic_bool render_next_input;
static vlc_mutex_t packet_lock = VLC_STATIC_MUTEX;
static bool rendering;
static uint64_t seek_epoch;
static struct {
    block_t *block;
    unsigned selection;
    uint64_t epoch;
    vlc_tick_t target;
    bool armed;
} pending;

#ifdef _WIN32
#define PROBE_EXPORT __declspec(dllexport)
#else
#define PROBE_EXPORT __attribute__((visibility("default")))
#endif
PROBE_EXPORT unsigned sw_subtitle_probe_state(void) {
    return atomic_load_explicit(&applied_state, memory_order_acquire);
}

PROBE_EXPORT void sw_subtitle_probe_enable_render(void) {
    atomic_store_explicit(&render_next_input, true, memory_order_release);
}

PROBE_EXPORT uint64_t sw_subtitle_probe_seek_epoch(void) {
    vlc_mutex_lock(&packet_lock);
    uint64_t epoch = seek_epoch;
    vlc_mutex_unlock(&packet_lock);
    return epoch;
}

PROBE_EXPORT bool sw_subtitle_probe_offer(unsigned selection, uint64_t epoch, int64_t target,
                                        int64_t start_us, int64_t end_us, const void *bytes, size_t size) {
    unsigned mask = selection & 3u;
    if ((mask != 1 && mask != 2) || target < 0 || target > INT32_MAX ||
        start_us < 0 || start_us > VLC_TICK_FROM_MS(target) || VLC_TICK_FROM_MS(target) >= end_us ||
        end_us > SW_CLOCK_TIMESTAMP_LIMIT || !bytes || !size || size > SW_SUBTITLE_HEAP_LIMIT)
        return false;
    vlc_mutex_lock(&packet_lock);
    block_t *block = NULL;
    if (rendering && !pending.block && seek_epoch == epoch && sw_subtitle_probe_state() == selection) {
        block = block_Alloc(size);
        if (block) {
            memcpy(block->p_buffer, bytes, size);
            block->i_pts = block->i_dts = VLC_TICK_0 + start_us;
            block->i_length = end_us - start_us;
            block->i_flags = BLOCK_FLAG_TYPE_I;
            pending.block = block;
            pending.selection = selection;
            pending.epoch = epoch;
            pending.target = VLC_TICK_FROM_MS(target);
            pending.armed = false;
        }
    }
    vlc_mutex_unlock(&packet_lock);
    return block != NULL;
}

/* Called with packet_lock held. */
static void discard_packet(void) {
    if (pending.block) block_Release(pending.block);
    pending.block = NULL;
}

static void begin_seek(void) {
    vlc_mutex_lock(&packet_lock);
    seek_epoch++;
    if (pending.armed) discard_packet();
    vlc_mutex_unlock(&packet_lock);
}

static void finish_seek(vlc_tick_t target, int status) {
    vlc_mutex_lock(&packet_lock);
    if (pending.block && pending.epoch != seek_epoch) {
        if (status != VLC_SUCCESS || pending.target != target)
            discard_packet();
        else
            pending.armed = true;
    }
    vlc_mutex_unlock(&packet_lock);
}

typedef struct {
    int64_t presentation_us;
    size_t size;
    uint8_t bytes[SW_CLOCK_SAMPLE_BYTES];
} encoded_sample;

typedef struct {
    encoded_sample packets[SW_CLOCK_SAMPLE_COUNT];
    unsigned count;
    bool unavailable;
} clock_capture;

struct demux_sys_t {
    es_out_t forwarding;
    es_out_t *output;
    demux_t *original;
    es_out_id_t *subtitles[2];
    es_out_id_t *video;
    clock_capture *clock;
    bool recover;
};

/* The fixture controls one native input at a time. Snapshot both samples together. */
static clock_capture *active_clock;

PROBE_EXPORT bool sw_subtitle_probe_read_clock(encoded_sample *output, size_t size) {
    vlc_mutex_lock(&packet_lock);
    bool ready = output && active_clock && size == sizeof(active_clock->packets) &&
                 !active_clock->unavailable && active_clock->count == SW_CLOCK_SAMPLE_COUNT;
    if (ready)
        memcpy(output, active_clock->packets, sizeof(active_clock->packets));
    vlc_mutex_unlock(&packet_lock);
    return ready;
}

static void disable_clock(clock_capture *clock) {
    if (!clock) return;
    vlc_mutex_lock(&packet_lock);
    clock->unavailable = true;
    vlc_mutex_unlock(&packet_lock);
}

static void capture_clock(clock_capture *clock, const block_t *block) {
    if (!clock || clock->unavailable || clock->count == SW_CLOCK_SAMPLE_COUNT)
        return;
    if (!block->i_buffer || block->i_buffer > SW_CLOCK_SAMPLE_BYTES) {
        disable_clock(clock);
        return;
    }
    vlc_mutex_lock(&packet_lock);
    encoded_sample *sample = &clock->packets[clock->count++];
    sample->presentation_us = block->i_pts - VLC_TICK_0;
    sample->size = block->i_buffer;
    memcpy(sample->bytes, block->p_buffer, sample->size);
    vlc_mutex_unlock(&packet_lock);
}

static demux_sys_t *state(es_out_t *out) {
    return (demux_sys_t *)out->p_sys;
}

static es_out_id_t *add_stream(es_out_t *out, const es_format_t *format) {
    demux_sys_t *owner = state(out);
    es_out_id_t *id = es_out_Add(owner->output, format);
    if (id && format->i_cat == VIDEO_ES) {
        if (owner->video)
            disable_clock(owner->clock);
        else
            owner->video = id;
    }
    if (id && format->i_cat == SPU_ES && format->psz_language) {
        if (!strcmp(format->psz_language, "eng")) owner->subtitles[0] = id;
        if (!strcmp(format->psz_language, "rus")) owner->subtitles[1] = id;
    }
    return id;
}

static void send_packet(demux_sys_t *owner, vlc_tick_t picture_time) {
    vlc_mutex_lock(&packet_lock);
    block_t *block = NULL;
    unsigned selection = 0;
    if (pending.block && pending.armed && picture_time >= VLC_TICK_0 + pending.target) {
        block = pending.block;
        selection = pending.selection;
        pending.block = NULL;
    }
    vlc_mutex_unlock(&packet_lock);
    if (!block) return;

    es_out_id_t *track = owner->subtitles[(selection & 3u) == 2];
    bool selected = false;
    if (picture_time < block->i_pts + block->i_length && track && sw_subtitle_probe_state() == selection &&
        es_out_Control(owner->output, ES_OUT_GET_ES_STATE, track, &selected) == VLC_SUCCESS && selected)
        es_out_Send(owner->output, track, block);
    else
        block_Release(block);
}

static int send_block(es_out_t *out, es_out_id_t *id, block_t *block) {
    demux_sys_t *owner = state(out);
    if (owner->recover) {
        /* Isolate the offered cue from the fixture's ordinary ASS packets. */
        if (id == owner->subtitles[0] || id == owner->subtitles[1]) {
            block_Release(block);
            return VLC_SUCCESS;
        }
        if (id == owner->video && block->i_pts > VLC_TICK_INVALID) {
            capture_clock(owner->clock, block);
            send_packet(owner, block->i_pts);
        }
    }
    return es_out_Send(owner->output, id, block);
}

static void remove_stream(es_out_t *out, es_out_id_t *id) {
    demux_sys_t *owner = state(out);
    for (unsigned i = 0; i < 2; i++)
        if (owner->subtitles[i] == id) owner->subtitles[i] = NULL;
    if (owner->video == id) {
        disable_clock(owner->clock);
        owner->video = NULL;
    }
    es_out_Del(owner->output, id);
}

static int control_stream(es_out_t *out, int query, va_list arguments) {
    return es_out_vaControl(state(out)->output, query, arguments);
}

static ssize_t read_bytes(stream_t *stream, void *buffer, size_t size) {
    return vlc_stream_ReadPartial(stream->p_source, buffer, size);
}

static int seek_bytes(stream_t *stream, uint64_t offset) {
    return vlc_stream_Seek(stream->p_source, offset);
}

static int control_bytes(stream_t *stream, int query, va_list arguments) {
    return vlc_stream_vaControl(stream->p_source, query, arguments);
}

static void close_bytes(stream_t *stream) {
    (void)stream;
}

static int demux_frame(demux_t *demux) {
    return demux_Demux(demux->p_sys->original);
}

static int demux_command(demux_t *demux, int query, va_list arguments) {
    demux_sys_t *owner = demux->p_sys;
    if ((query == DEMUX_SET_TIME || query == DEMUX_SET_POSITION) &&
        owner->clock && owner->clock->count < SW_CLOCK_SAMPLE_COUNT)
        disable_clock(owner->clock);
    if (owner->recover && query == DEMUX_SET_TIME) {
        va_list copy;
        va_copy(copy, arguments);
        vlc_tick_t position = va_arg(copy, vlc_tick_t);
        va_end(copy);
        begin_seek();
        int status = demux_vaControl(owner->original, query, arguments);
        finish_seek(position, status);
        return status;
    }
    if (owner->recover && query == DEMUX_SET_POSITION) {
        begin_seek();
        finish_seek(0, VLC_EGENERIC);
    }
    if (query == DEMUX_SET_ES && owner->subtitles[0] && owner->subtitles[1]) {
        bool active[2] = {false, false};
        int first = es_out_Control(owner->output, ES_OUT_GET_ES_STATE, owner->subtitles[0], &active[0]);
        int second = es_out_Control(owner->output, ES_OUT_GET_ES_STATE, owner->subtitles[1], &active[1]);
        if (first == VLC_SUCCESS && second == VLC_SUCCESS) {
            unsigned previous = atomic_load_explicit(&applied_state, memory_order_relaxed);
            unsigned mask = (active[0] ? 1u : 0) | (active[1] ? 2u : 0);
            atomic_store_explicit(&applied_state, ((previous & ~3u) + 4u) | mask, memory_order_release);
        }
    }
    return demux_vaControl(owner->original, query, arguments);
}

static int open_probe(vlc_object_t *object) {
    demux_t *demux = (demux_t *)object;
    demux_sys_t *owner = calloc(1, sizeof(*owner));
    if (!owner) return VLC_ENOMEM;
    stream_t *proxy = vlc_stream_CommonNew(object, close_bytes);
    if (!proxy) {
        free(owner);
        return VLC_ENOMEM;
    }
    owner->output = demux->out;
    owner->recover = atomic_exchange_explicit(&render_next_input, false, memory_order_acq_rel);
    if (owner->recover)
        owner->clock = calloc(1, sizeof(*owner->clock));
    owner->forwarding = (es_out_t){
        .pf_add = add_stream, .pf_send = send_block, .pf_del = remove_stream, .pf_control = control_stream,
        .p_sys = (es_out_sys_t *)owner,
    };
    proxy->p_source = demux->s;
    proxy->pf_read = read_bytes;
    proxy->pf_seek = seek_bytes;
    proxy->pf_control = control_bytes;
    owner->original = demux_New(object, "avformat", demux->psz_location, proxy, &owner->forwarding);
    if (!owner->original) {
        vlc_stream_Delete(proxy);
        free(owner->clock);
        free(owner);
        return VLC_EGENERIC;
    }
    demux->p_sys = owner;
    demux->pf_demux = demux_frame;
    demux->pf_control = demux_command;
    if (owner->recover) {
        vlc_mutex_lock(&packet_lock);
        seek_epoch++;
        rendering = true;
        active_clock = owner->clock;
        vlc_mutex_unlock(&packet_lock);
    }
    return VLC_SUCCESS;
}

static void close_probe(vlc_object_t *object) {
    demux_t *demux = (demux_t *)object;
    if (demux->p_sys->recover) {
        vlc_mutex_lock(&packet_lock);
        rendering = false;
        active_clock = NULL;
        discard_packet();
        vlc_mutex_unlock(&packet_lock);
    }
    demux_Delete(demux->p_sys->original);
    free(demux->p_sys->clock);
    free(demux->p_sys);
}

vlc_module_begin()
    set_shortname("SyncWatch applied subtitle probe")
    set_capability("demux", 0)
    set_callbacks(open_probe, close_probe)
    add_shortcut("swapplied")
vlc_module_end()
