/* SPDX-License-Identifier: Apache-2.0 */
#include <strings.h>
#include <vlc_common.h>
#include <vlc_plugin.h>
#include <vlc_demux.h>
#include <vlc_es_out.h>
#include <vlc_stream.h>
#include <stdatomic.h>
#include <string.h>

/* This module checks the two authored tracks in the native verifier. */
static atomic_uint applied_state;

#ifdef _WIN32
__declspec(dllexport)
#else
__attribute__((visibility("default")))
#endif
unsigned sw_subtitle_probe_state(void) {
    return atomic_load_explicit(&applied_state, memory_order_acquire);
}

struct demux_sys_t {
    es_out_t forwarding;
    es_out_t *output;
    demux_t *original;
    es_out_id_t *subtitles[2];
};

static demux_sys_t *state(es_out_t *out) {
    return (demux_sys_t *)out->p_sys;
}

static es_out_id_t *add_stream(es_out_t *out, const es_format_t *format) {
    demux_sys_t *owner = state(out);
    es_out_id_t *id = es_out_Add(owner->output, format);
    if (id && format->i_cat == SPU_ES && format->psz_language) {
        if (!strcmp(format->psz_language, "eng")) owner->subtitles[0] = id;
        if (!strcmp(format->psz_language, "rus")) owner->subtitles[1] = id;
    }
    return id;
}

static int send_block(es_out_t *out, es_out_id_t *id, block_t *block) {
    return es_out_Send(state(out)->output, id, block);
}

static void remove_stream(es_out_t *out, es_out_id_t *id) {
    demux_sys_t *owner = state(out);
    for (unsigned i = 0; i < 2; i++)
        if (owner->subtitles[i] == id) owner->subtitles[i] = NULL;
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
    if (query == DEMUX_SET_ES) {
        bool active[2] = {false, false};
        for (unsigned i = 0; i < 2; i++) {
            if (owner->subtitles[i])
                es_out_Control(owner->output, ES_OUT_GET_ES_STATE, owner->subtitles[i], &active[i]);
        }
        unsigned previous = atomic_load_explicit(&applied_state, memory_order_relaxed);
        unsigned mask = (active[0] ? 1u : 0) | (active[1] ? 2u : 0);
        atomic_store_explicit(&applied_state, ((previous & ~3u) + 4u) | mask, memory_order_release);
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
        free(owner);
        return VLC_EGENERIC;
    }
    demux->p_sys = owner;
    demux->pf_demux = demux_frame;
    demux->pf_control = demux_command;
    return VLC_SUCCESS;
}

static void close_probe(vlc_object_t *object) {
    demux_t *demux = (demux_t *)object;
    demux_Delete(demux->p_sys->original);
    free(demux->p_sys);
}

vlc_module_begin()
    set_shortname("SyncWatch applied subtitle probe")
    set_capability("demux", 0)
    set_callbacks(open_probe, close_probe)
    add_shortcut("swapplied")
vlc_module_end()
