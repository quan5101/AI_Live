###############################################################################
#  Output — RTMP 推流输出 (python_rtmpstream with PyAV FFmpeg fallback)
###############################################################################

import queue
import threading
import time
from fractions import Fraction
from typing import TYPE_CHECKING, Optional

import numpy as np
from registry import register
from streamout.base_output import BaseOutput
from utils.logger import logger

if TYPE_CHECKING:
    from avatars.base_avatar import BaseAvatar


@register("streamout", "rtmp")
class RTMPOutput(BaseOutput):
    """RTMP output — uses python_rtmpstream if available, otherwise PyAV (FFmpeg/NVENC)."""

    def __init__(self, opt=None, parent: Optional["BaseAvatar"] = None, **kwargs):
        super().__init__(opt, parent)
        self.push_url = getattr(opt, "push_url", "rtmp://127.0.0.1:1935/live/livestream")
        self.width = getattr(opt, "W", 450)
        self.height = getattr(opt, "H", 450)
        self.fps = int(getattr(opt, "fps", 25))
        self.bitrate = int(getattr(opt, "bitrate", 2500000))
        self._sample_rate = getattr(parent, "sample_rate", 16000) if parent else int(getattr(opt, "sample_rate", 16000))

        self._streamer = None
        self._use_pyav = False
        self._lock = threading.Lock()
        self._container = None
        self._vstream = None
        self._astream = None
        self._aresampler = None
        self._afifo = None
        self._out_sample_rate = 44100
        self._vpts = 0
        self._apts = 0
        self._audio_queue: queue.Queue = queue.Queue()
        self._audio_pending = np.array([], dtype=np.int16)
        self._quit_event = False
        self._starttime = 0.0
        self._totalframe = 0

        self.framecount = 0
        self.lasttime = time.perf_counter()
        self.totaltime = 0.0

    def start(self) -> None:
        self._audio_queue = queue.Queue()
        self._audio_pending = np.array([], dtype=np.int16)
        self._quit_event = False

    def _init_streamer(self, frame_height: int, frame_width: int) -> None:
        # Try upstream python_rtmpstream first
        try:
            from rtmp_streaming import StreamerConfig, Streamer

            sc = StreamerConfig()
            sc.source_width = frame_width
            sc.source_height = frame_height
            sc.stream_width = frame_width
            sc.stream_height = frame_height
            sc.stream_fps = self.fps
            sc.stream_bitrate = self.bitrate
            sc.stream_profile = "main"
            sc.audio_channel = 1
            sc.sample_rate = self._sample_rate
            sc.stream_server = self.push_url

            self._streamer = Streamer()
            self._streamer.init(sc)
            self._use_pyav = False
            self._starttime = time.perf_counter()
            self._totalframe = 0
            logger.info(
                f"RTMP output started via python_rtmpstream: {self.push_url} "
                f"({frame_width}x{frame_height} @ {self.fps}fps)"
            )
            return
        except ImportError:
            pass

        # Fallback: PyAV native FFmpeg FLV/RTMP muxer (zero MSVC compile)
        import av

        # H.264 yuv420p requires even dimensions
        enc_w = frame_width if frame_width % 2 == 0 else frame_width - 1
        enc_h = frame_height if frame_height % 2 == 0 else frame_height - 1
        self._enc_size = (enc_w, enc_h)

        container = av.open(self.push_url, mode="w", format="flv")
        vstream = None
        for codec_name, codec_opts in (
            ("h264_nvenc", {"preset": "p4", "tune": "ll", "g": str(self.fps * 2)}),
            ("libx264", {"preset": "ultrafast", "tune": "zerolatency", "g": str(self.fps * 2)}),
        ):
            try:
                vs = container.add_stream(codec_name, rate=self.fps)
                vs.width = enc_w
                vs.height = enc_h
                vs.pix_fmt = "yuv420p"
                vs.bit_rate = self.bitrate
                vs.time_base = Fraction(1, self.fps)
                vs.options = codec_opts
                # Probe encoder open by checking codec_context later on first encode; nvenc may fail at open
                vs.codec_context.open()
                vstream = vs
                logger.info(f"RTMP PyAV video codec selected: {codec_name}")
                break
            except Exception as exc:
                logger.warning(f"RTMP codec {codec_name} unavailable ({exc}), trying next...")
                # Re-open container cleanly after failed stream setup
                try:
                    container.close()
                except Exception:
                    pass
                container = av.open(self.push_url, mode="w", format="flv")

        if vstream is None:
            raise RuntimeError("No working H.264 encoder (h264_nvenc or libx264) found in PyAV")

        astream = container.add_stream("aac", rate=self._out_sample_rate, layout="mono")
        astream.bit_rate = 96000
        astream.time_base = Fraction(1, self._out_sample_rate)

        self._container = container
        self._vstream = vstream
        self._astream = astream
        self._aresampler = av.AudioResampler(format="fltp", layout="mono", rate=self._out_sample_rate)
        self._afifo = av.AudioFifo()
        self._vpts = 0
        self._apts = 0
        self._use_pyav = True
        self._starttime = time.perf_counter()
        self._totalframe = 0
        logger.info(
            f"RTMP output started via PyAV: {self.push_url} "
            f"({enc_w}x{enc_h} @ {self.fps}fps, audio={self._sample_rate}Hz -> {self._out_sample_rate}Hz mono AAC)"
        )

    def _mux_audio_pyav(self, pcm_int16: np.ndarray) -> None:
        import av

        if pcm_int16.size == 0 or self._astream is None:
            return
        af = av.AudioFrame.from_ndarray(pcm_int16.reshape(1, -1), format="s16", layout="mono")
        af.sample_rate = self._sample_rate
        for resampled in self._aresampler.resample(af):
            self._afifo.write(resampled)
        frame_size = getattr(self._astream.codec_context, "frame_size", 0) or 1024
        while self._afifo.samples >= frame_size:
            out_frame = self._afifo.read(frame_size)
            if out_frame is None:
                break
            out_frame.pts = self._apts
            out_frame.time_base = Fraction(1, self._out_sample_rate)
            self._apts += out_frame.samples
            for packet in self._astream.encode(out_frame):
                self._container.mux(packet)

    def push_video_frame(self, frame) -> None:
        if not isinstance(frame, np.ndarray) or self._quit_event:
            return

        if not self._use_pyav and self._streamer is None:
            self.height, self.width = frame.shape[:2]
            with self._lock:
                self._init_streamer(self.height, self.width)
                while not self._audio_queue.empty():
                    buffered = self._audio_queue.get()
                    if self._use_pyav:
                        self._mux_audio_pyav(buffered)
                    else:
                        self._streamer.stream_frame_audio(buffered.astype(np.float32) / 32767.0)

        if self._use_pyav:
            import av
            import cv2

            enc_w, enc_h = self._enc_size
            if frame.shape[1] != enc_w or frame.shape[0] != enc_h:
                frame = cv2.resize(frame, (enc_w, enc_h))

            vf = av.VideoFrame.from_ndarray(frame, format="bgr24")
            vf.pts = self._vpts
            vf.time_base = Fraction(1, self.fps)
            self._vpts += 1

            with self._lock:
                for packet in self._vstream.encode(vf):
                    self._container.mux(packet)
        else:
            import cv2

            rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            self._streamer.stream_frame(rgb_frame)

        frame_period = 1.0 / max(1, self.fps)
        delay = self._starttime + self._totalframe * frame_period - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
        self._totalframe += 1

        self.totaltime += time.perf_counter() - self.lasttime
        self.framecount += 1
        self.lasttime = time.perf_counter()
        if self.framecount == 100:
            logger.info(f"------actual avg final fps:{self.framecount / self.totaltime:.4f}")
            self.framecount = 0
            self.totaltime = 0.0

    def push_audio_frame(self, frame, eventpoint=None) -> None:
        if not isinstance(frame, np.ndarray) or self._quit_event:
            return

        if frame.dtype != np.int16:
            pcm_i16 = (np.clip(frame, -1.0, 1.0) * 32767.0).astype(np.int16)
        else:
            pcm_i16 = frame

        if self._use_pyav:
            with self._lock:
                self._mux_audio_pyav(pcm_i16)
            if self.parent:
                self.parent.notify(eventpoint)
        elif self._streamer:
            self._streamer.stream_frame_audio(pcm_i16.astype(np.float32) / 32767.0)
            if self.parent:
                self.parent.notify(eventpoint)
        else:
            self._audio_queue.put(pcm_i16)

    def stop(self) -> None:
        self._quit_event = True
        with self._lock:
            if self._container is not None:
                try:
                    for packet in self._vstream.encode():
                        self._container.mux(packet)
                    for packet in self._astream.encode():
                        self._container.mux(packet)
                except Exception:
                    pass
                try:
                    self._container.close()
                except Exception:
                    pass
                self._container = None
                self._vstream = None
                self._astream = None
        self._streamer = None
        logger.info("RTMP output stopped")
