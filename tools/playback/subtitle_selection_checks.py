# SPDX-License-Identifier: Apache-2.0
"""Verify subtitle selection against the native playback owner."""

import ctypes as c
import json
from pathlib import Path
import sys
import time


class Selection(c.Structure):
    _fields_ = [("owner", c.c_uint64), ("generation", c.c_uint64), ("epoch", c.c_uint64),
                ("size", c.c_uint64),
                ("track", c.c_int32), ("subtitle_count", c.c_uint32),
                ("language", c.c_char * 32)]


def check(library, vlc, revision, movie, ambiguous, lookup=None):
    api = c.CDLL(str(library))
    handle = c.c_void_p

    def bind(name, *arguments):
        function = getattr(api, "sw_playback_" + name)
        function.argtypes = [handle, *arguments]
        function.restype = c.c_int
        return function

    create = api.sw_playback_open
    create.argtypes = [c.c_char_p, c.c_char_p, c.c_int, handle, c.POINTER(handle)]
    create.restype = c.c_int
    close = api.sw_playback_close
    close.argtypes, close.restype = [handle], None
    load = bind("load", c.c_uint64, c.c_char_p)
    tracks = bind("tracks", c.c_uint64, c.c_int, c.POINTER(c.c_int32), c.c_size_t, c.POINTER(c.c_size_t))
    select = bind("select_track", c.c_uint64, c.c_int, c.c_int32)
    selected = bind("selected_track", c.c_uint64, c.c_int, c.POINTER(c.c_int32))
    seek = bind("seek", c.c_uint64, c.c_int64)
    capture = bind("capture_subtitle", c.c_uint64, c.POINTER(Selection))
    confirm = bind("confirm_subtitle", c.POINTER(Selection))
    read_at = bind("read_at", c.c_uint64, c.c_uint64, c.c_void_p, c.c_size_t, c.POINTER(c.c_size_t))

    def await_value(read, label):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            value = read()
            if value:
                return value
            time.sleep(.02)
        raise AssertionError(label)

    def choices(player, generation, expected):
        ids = (c.c_int32 * 16)()
        count = c.c_size_t()
        def read():
            assert tracks(player, generation, 1, ids, len(ids), c.byref(count)) == 0
            available = [number for number in ids[:count.value] if number >= 0]
            return available if len(available) == expected else None
        return await_value(read, "Subtitle choices did not become available")

    def choose(player, generation, track):
        assert select(player, generation, 1, track) == 0
        current = c.c_int32()
        await_value(lambda: selected(player, generation, 1, c.byref(current)) == 0 and current.value == track,
                    "VLC did not report the selected subtitle")

    def observe(player, generation, expected_id, language):
        result = Selection()
        await_value(lambda: capture(player, generation, c.byref(result)) == 0,
                    "The selected subtitle was not captured")
        assert result.generation == generation and result.track == expected_id
        assert result.subtitle_count == 2 and result.language == language
        assert confirm(player, c.byref(result)) == 0
        return result

    def cue(player, generation, selection, expected, expected_match, extra=0, size=None):
        buffer = c.create_string_buffer(4096)
        count = c.c_size_t()

        def pinned_read(offset, capacity):
            assert read_at(player, generation, offset, buffer, capacity, c.byref(count)) == 0
            return buffer.raw[:count.value]

        outcome = lookup(size or selection.size, selection.language.decode("ascii"),
                         selection.subtitle_count + extra, pinned_read)
        assert outcome["activeStartMs"] == expected and outcome["selectedTrackMatched"] == expected_match
        assert outcome["pinnedInputStable"] and not outcome["heapLimited"] and not outcome["readLimited"]
        assert outcome["sourceViaOwner"]

    player = handle()
    assert create(str(vlc).encode(), revision.encode(), 0, None, c.byref(player)) == 0
    try:
        assert load(player, 1, str(movie).encode()) == 0
        first, second = choices(player, 1, 2)
        choose(player, 1, first)
        old = observe(player, 1, first, b"eng")
        if lookup:
            cue(player, 1, old, 20, True)
            assert confirm(player, c.byref(old)) == 0
            cue(player, 1, old, -1, False, extra=1)
        assert seek(player, 1, 1000) == 0
        assert confirm(player, c.byref(old)) == 3
        current = observe(player, 1, first, b"eng")
        assert seek(player, 1, 1000) == 0
        assert confirm(player, c.byref(current)) == 3
        current = observe(player, 1, first, b"eng")
        choose(player, 1, second)
        assert confirm(player, c.byref(current)) == 3
        selected_second = observe(player, 1, second, b"rus")
        if lookup:
            cue(player, 1, selected_second, 183180, True)
            assert confirm(player, c.byref(selected_second)) == 0
        choose(player, 1, -1)
        assert capture(player, 1, c.byref(Selection())) == 2
        assert confirm(player, c.byref(selected_second)) == 3

        assert load(player, 2, str(ambiguous).encode()) == 0
        assert confirm(player, c.byref(selected_second)) == 3
        if lookup:
            cue(player, 2, old, -1, False, size=ambiguous.stat().st_size)
        for track in choices(player, 2, 2):
            choose(player, 2, track)
            result = Selection()
            assert capture(player, 2, c.byref(result)) == 2
            assert not result.generation
    finally:
        close(player)
    next_player = handle()
    assert create(str(vlc).encode(), revision.encode(), 0, None, c.byref(next_player)) == 0
    try:
        assert load(next_player, 1, str(movie).encode()) == 0
        assert confirm(next_player, c.byref(old)) == 3
    finally:
        close(next_player)
    return {"selectedTracks": 2, "seekInvalidates": True, "selectionInvalidates": True, "ownerScoped": True,
            "replacementInvalidates": True, "disabledRefused": True, "duplicatesRefused": True,
            "matchesThroughPinnedInput": lookup is not None}


if __name__ == "__main__":
    library, vlc, revision, movie, ambiguous = sys.argv[1:]
    print(json.dumps(check(Path(library).resolve(), Path(vlc).resolve(), revision,
                           Path(movie).resolve(), Path(ambiguous).resolve()), sort_keys=True))
