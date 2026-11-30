# SPDX-License-Identifier: Apache-2.0
"""Observe recovered ASS packets in decoded frames from a marked fixture."""

import contextlib
import ctypes as c
import hashlib

from applied_subtitle_check import POINTER, fixture_player, select_applied, subtitle_tracks, wait_for


WIDTH, HEIGHT = 320, 180
PITCH = WIDTH * 4
LOCK = c.CFUNCTYPE(POINTER, POINTER, c.POINTER(POINTER))
DISPLAY = c.CFUNCTYPE(None, POINTER, POINTER)


class EncodedSample(c.Structure):
    _fields_ = [("presentation_us", c.c_int64), ("size", c.c_size_t), ("data", c.c_ubyte * (64 * 1024))]


class Frames:
    def __init__(self):
        data = (c.c_ubyte * (PITCH * HEIGHT + 31))()
        self.pixels = (c.c_ubyte * (PITCH * HEIGHT)).from_buffer(data, -c.addressof(data) % 32)
        self.latest = (0, 0, 0, 0)
        self.lock = LOCK(self.buffer)
        self.display = DISPLAY(self.observe)

    def buffer(self, _opaque, planes):
        planes[0] = c.addressof(self.pixels)
        return None

    def observe(self, _opaque, _picture):
        pixels = self.pixels
        marker = pixels[8 * PITCH + 8 * 4]
        split = len(pixels) // 2

        def white(start, end):
            return sum(pixels[i] > 235 and pixels[i + 1] > 235 and pixels[i + 2] > 235
                       for i in range(start, end, 4))

        self.latest = (self.latest[0] + 1, marker, white(0, split), white(split, len(pixels)))


def check(playback, library, plugin, movie, revision, lookup, *, expected_origin=0,
          expected_intervals=((20000, 220000000), (183180000, 220000000))):
    input_api = c.CDLL(str(playback))

    def binding(api, name, result, *arguments):
        call = getattr(api, name)
        call.argtypes, call.restype = arguments, result
        return call

    source = POINTER()
    open_input = binding(input_api, "sw_media_input_open", c.c_int, c.c_char_p, c.POINTER(POINTER))
    close_input = binding(input_api, "sw_media_input_close", None, POINTER)
    extent = binding(input_api, "sw_media_input_extent", c.c_int, POINTER, c.POINTER(c.c_uint64), c.POINTER(c.c_uint64))
    descriptor = binding(input_api, "sw_media_input_descriptor", c.c_int, POINTER)
    read_at = binding(input_api, "sw_media_input_read_at", c.c_int, POINTER, c.c_uint64, POINTER,
                      c.c_size_t, c.POINTER(c.c_size_t))
    assert open_input(str(movie).encode(), c.byref(source)) == 0
    with contextlib.ExitStack() as cleanup:
        cleanup.callback(close_input, source)
        size, offset = c.c_uint64(), c.c_uint64()
        assert extent(source, c.byref(size), c.byref(offset)) == 0
        fd = descriptor(source)
        assert fd >= 0
        frames = Frames()
        native, extension, player = cleanup.enter_context(
            fixture_player(library, plugin, f"fd/swapplied://{fd}".encode(), revision, b"vmem"))
        enable = binding(extension, "sw_subtitle_probe_enable_render", None)
        state = binding(extension, "sw_subtitle_probe_state", c.c_uint)
        epoch = binding(extension, "sw_subtitle_probe_seek_epoch", c.c_uint64)
        read_clock = binding(extension, "sw_subtitle_probe_read_clock", c.c_bool, c.POINTER(EncodedSample), c.c_size_t)
        offer = binding(extension, "sw_subtitle_probe_offer", c.c_bool, c.c_uint, c.c_uint64, c.c_int64, c.c_int64,
                        c.c_int64, c.c_char_p, c.c_size_t)
        seek = native("media_player_set_time", None, POINTER, c.c_int64)
        clock = native("media_player_get_time", c.c_int64, POINTER)
        enable()
        native("video_set_callbacks", None, POINTER, LOCK, POINTER, DISPLAY, POINTER)(
            player, frames.lock, None, frames.display, None)
        native("video_set_format", None, POINTER, c.c_char_p, c.c_uint, c.c_uint, c.c_uint)(
            player, b"RV32", WIDTH, HEIGHT, PITCH)
        assert native("media_player_play", c.c_int, POINTER)(player) == 0
        first, second = subtitle_tracks(native, player)
        wait_for(lambda: frames.latest[0] >= 3 and 105 <= frames.latest[1] <= 145,
                 "The unmarked source frame did not appear")
        assert not any(frames.latest[2:])
        samples = (EncodedSample * 2)()
        wait_for(lambda: read_clock(samples, c.sizeof(samples)), "The input did not provide two encoded video timestamps")
        assert not read_clock(samples, c.sizeof(samples) - 1)
        clock_samples = [(sample.presentation_us, hashlib.sha256(memoryview(sample.data)[:sample.size]).digest())
                         for sample in samples]

        buffer = c.create_string_buffer(4096)
        count = c.c_size_t()

        def read(position, capacity):
            assert read_at(source, position, buffer, capacity, c.byref(count)) == 0
            return buffer.raw[:count.value]

        def caption(language, position):
            result = lookup(size.value, language, 2, position, read, clock_samples=clock_samples)
            assert result["timelineMatched"] and result["timelineOriginUs"] == expected_origin, result
            payload = result["captionPayload"]
            return result["activeStartUs"], result["activeEndUs"], payload, len(payload)

        def marked_frame(previous, position, marker, subtitle):
            def matches():
                sequence, value, top, bottom = frames.latest
                pixels = (top >= 20, bottom >= 20)
                current = clock(player)
                if (sequence > previous and value in marker and pixels == subtitle and
                        position - 250 <= current <= position + 1500):
                    return current, top, bottom
                return None

            try:
                return wait_for(matches, "The marked frame did not contain the expected subtitle")
            except AssertionError as error:
                raise AssertionError(f"Seek {position} sampled frame {frames.latest} at {clock(player)} ms") from error

        def seek_and_observe(position, marker, subtitle):
            previous = frames.latest[0]
            seek(player, position)
            return marked_frame(previous, position, marker, subtitle)

        position = 200000
        stamp, digest = clock_samples[1]
        for invalid in (list(reversed(clock_samples)), [clock_samples[0], (stamp + 1, digest)]):
            refused = lookup(size.value, "eng", 2, position, read, clock_samples=invalid)
            assert refused["selectedTrackMatched"] and not refused["timelineMatched"] and not refused["captionPayload"]
        bright, dark = range(170, 216), range(45, 91)
        first_state = select_applied(native, state, player, first, 1)
        assert caption("eng", 19) == (-1, -1, b"", 0)
        at_start = caption("eng", 20)
        assert at_start[:2] == expected_intervals[0] and at_start[2], at_start[:2]
        control_frame = seek_and_observe(position, bright, (False, False))
        first_epoch = epoch()
        first_packet = caption("eng", position)
        assert first_packet[:2] == expected_intervals[0] and first_packet[2], first_packet[:2]
        assert offer(first_state, first_epoch, position, *first_packet)
        assert not offer(first_state, first_epoch, position, *first_packet)
        first_frame = seek_and_observe(position, bright, (False, True))
        assert not offer(first_state, first_epoch, position, *first_packet)

        second_state = select_applied(native, state, player, second, 2)
        second_epoch = epoch()
        assert not offer(first_state, second_epoch, position, *first_packet)
        second_packet = caption("rus", position)
        assert second_packet[:2] == expected_intervals[1] and second_packet[2], second_packet[:2]
        assert offer(second_state, second_epoch, position, *second_packet)
        second_frame = seek_and_observe(position, bright, (True, False))

        assert offer(second_state, epoch(), 219000, *second_packet)
        seek_and_observe(219000, bright, (True, False))
        elapsed_frame = marked_frame(frames.latest[0], 220000, dark, (False, False))

        after_expiry = 225000
        at_end = caption("rus", 220000)
        if expected_intervals[1][1] > 220000000:
            assert at_end[:2] == expected_intervals[1] and at_end[2], at_end[:2]
        else:
            assert at_end == (-1, -1, b"", 0)
        assert caption("rus", 220001) == (-1, -1, b"", 0)
        assert caption("eng", 223000) == (-1, -1, b"", 0)
        assert caption("rus", after_expiry) == (-1, -1, b"", 0)
        assert offer(second_state, epoch(), position, *second_packet)
        expired_frame = seek_and_observe(after_expiry, dark, (False, False))
        clean_frame = seek_and_observe(position, bright, (False, False))
        return {"timelineOriginUs": expected_origin, "mismatchedClockRefused": True,
                "packetIntervalsUs": [first_packet[:2], second_packet[:2]],
                "controlFrame": control_frame, "firstFrame": first_frame, "secondFrame": second_frame,
                "elapsedFrame": elapsed_frame, "samePositionInvalidates": True,
                "expiredFrame": expired_frame,
                "supersededFrame": clean_frame, "staleSelectionRefused": True, "physicalOutputAccepted": False}
