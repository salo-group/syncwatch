# SPDX-License-Identifier: Apache-2.0
"""Exercise the applied decoder selection through an owned VLC demux module."""

import contextlib
import ctypes
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import wave

from subtitle_preroll_probe.verify import verify_vlc_runtime


POINTER = ctypes.c_void_p


class Description(ctypes.Structure):
    pass


Description._fields_ = [("id", ctypes.c_int), ("name", ctypes.c_char_p),
                        ("next", ctypes.POINTER(Description))]


def wait_for(read, error):
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        value = read()
        if value:
            return value
        time.sleep(.02)
    raise AssertionError(error)


@contextlib.contextmanager
def fixture_player(library, plugin, location, revision, video_output=b"vdummy"):
    dlls = os.add_dll_directory(str(library.parent)) if os.name == "nt" else contextlib.nullcontext()
    with dlls, contextlib.ExitStack() as cleanup:
        previous = os.environ.get("VLC_PLUGIN_PATH")
        os.environ["VLC_PLUGIN_PATH"] = str(plugin.parent)
        if previous is None:
            cleanup.callback(os.environ.pop, "VLC_PLUGIN_PATH", None)
        else:
            cleanup.callback(os.environ.__setitem__, "VLC_PLUGIN_PATH", previous)
        api = ctypes.CDLL(str(library))
        extension = ctypes.CDLL(str(plugin))
        if os.name == "nt":
            load = extension.sw_subtitle_probe_load_runtime
            unload = extension.sw_subtitle_probe_release_runtime
            load.argtypes, load.restype = [], ctypes.c_int
            unload.argtypes, unload.restype = [], None
            cleanup.callback(unload)
            assert load()
        def native(name, result, *arguments):
            call = getattr(api, "libvlc_" + name)
            call.argtypes, call.restype = arguments, result
            return call

        assert native("get_changeset", ctypes.c_char_p)().decode("ascii") == revision
        options = [b"--ignore-config", b"--no-plugins-cache", b"--quiet", b"--no-sub-autodetect-file",
                   b"--avcodec-hw=none", b"--intf=dummy", b"--vout=" + video_output, b"--aout=adummy",
                   b"--no-video-title-show", b"--no-osd"]
        if video_output == b"vmem":
            options.append(b"--codec=avcodec,rawvideo,araw")
        start = native("new", POINTER, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p))
        instance = start(len(options), (ctypes.c_char_p * len(options))(*options))
        assert instance
        cleanup.callback(native("release", None, POINTER), instance)
        media = native("media_new_location", POINTER, POINTER, ctypes.c_char_p)(instance, location)
        assert media
        cleanup.callback(native("media_release", None, POINTER), media)
        player = native("media_player_new_from_media", POINTER, POINTER)(media)
        assert player
        cleanup.callback(native("media_player_release", None, POINTER), player)
        cleanup.callback(native("media_player_stop", None, POINTER), player)
        yield native, extension, player


def subtitle_tracks(native, player):
    count = native("video_get_spu_count", ctypes.c_int, POINTER)
    wait_for(lambda: count(player) == 3, "Both authored subtitles did not become available")
    description_type = ctypes.POINTER(Description)
    head = row = native("video_get_spu_description", description_type, POINTER)(player)
    identifiers = []
    try:
        while row:
            if row.contents.id >= 0:
                identifiers.append(row.contents.id)
            row = row.contents.next
    finally:
        native("track_description_list_release", None, description_type)(head)
    assert len(identifiers) == 2
    return identifiers


def select_applied(native, state, player, target, expected):
    before = state() >> 2
    assert native("video_set_spu", ctypes.c_int, POINTER, ctypes.c_int)(player, target) == 0

    def applied():
        value = state()
        return value if value >> 2 > before and value & 3 == expected else None

    return wait_for(applied, "The decoder did not reach the requested subtitle state")


def check(library, plugin, movie, revision):
    verify_vlc_runtime(library, revision)
    # Select the probe for this input. Let the audio companion use its normal demuxer.
    location = ("file/swapplied" + movie.as_uri()[len("file"):]).encode()
    with (tempfile.TemporaryDirectory(prefix="sw-applied-subtitle-") as directory,
          fixture_player(library, plugin, location, revision) as (native, extension, player)):
        state = extension.sw_subtitle_probe_state
        state.argtypes, state.restype = [], ctypes.c_uint
        assert native("media_player_play", ctypes.c_int, POINTER)(player) == 0
        first, second = subtitle_tracks(native, player)
        clock = native("media_player_get_time", ctypes.c_int64, POINTER)
        initial = clock(player)
        audio_count = native("audio_get_track_count", ctypes.c_int, POINTER)
        initial_audio_count = audio_count(player)
        audio = Path(directory) / "companion.wav"
        with wave.open(str(audio), "wb") as track:
            track.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            track.writeframes(bytes(16000))
        observed = []
        for target, expected in ((first, 1), (second, 2), (first, 1), (-1, 0)):
            if target == second:
                attach = native("media_player_add_slave", ctypes.c_int, POINTER, ctypes.c_int,
                                ctypes.c_char_p, ctypes.c_bool)
                assert attach(player, 1, audio.as_uri().encode(), True) == 0
            observed.append(select_applied(native, state, player, target, expected) & 3)
        wait_for(lambda: clock(player) > max(initial, 0), "Playback clock did not advance")
        wait_for(lambda: audio_count(player) > initial_audio_count, "The companion audio did not appear")
        return {"appliedDecoderMasks": observed, "externalAudioAttached": True, "clockAdvanced": True}


if __name__ == "__main__":
    library, plugin, movie, revision = sys.argv[1:]
    print(json.dumps(check(Path(library).resolve(), Path(plugin).resolve(),
                           Path(movie).resolve(), revision), sort_keys=True))
