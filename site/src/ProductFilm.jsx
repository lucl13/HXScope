import { useState, useRef, useEffect } from "react";
import {
  Play,
  Pause,
  RotateCcw,
  Maximize,
  Minimize,
  ArrowUpRight,
} from "lucide-react";
import { chapters, caption, duration, closing } from "./chapters";
import "./film.css";

const time = (s) =>
  Math.floor(s / 60) + ":" + String(Math.floor(s % 60)).padStart(2, "0");
export function ProductFilm() {
  const video = useRef(null);
  const player = useRef(null);
  const pending = useRef(null);
  const localUrl = useRef(null);
  const [loading, setLoading] = useState(false);
  const [t, setTime] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [full, setFull] = useState(false);
  const [error, setError] = useState(false);
  const current =
    t >= closing ? -1 : chapters.findLastIndex((c) => c.start <= t);
  const play = () => {
    if (pending.current) {
      pending.current.resume = true;
      setPlaying(true);
      return;
    }
    video.current.play().catch((event) => {
      if (event.name === "NotSupportedError") setError(true);
    });
  };
  function toggle() {
    if (pending.current) {
      pending.current.resume = !pending.current.resume;
      setPlaying(pending.current.resume);
    } else if (video.current.paused) play();
    else video.current.pause();
  }
  async function seek(seconds, start = false) {
    const el = video.current;
    setTime(seconds);
    if (pending.current) {
      pending.current.seconds = seconds;
      if (start) pending.current.resume = true;
      setPlaying(pending.current.resume);
      return;
    }
    if (
      localUrl.current ||
      (el.seekable.length && el.seekable.end(el.seekable.length - 1) >= seconds)
    ) {
      el.currentTime = seconds;
      if (start) play();
      return;
    }
    // Some static hosts return the whole MP4 for byte ranges. Buffer once on demand.
    const controller = new AbortController();
    const request = { seconds, resume: start || !el.paused, controller };
    pending.current = request;
    setPlaying(request.resume);
    setLoading(true);
    setError(false);
    el.pause();
    try {
      const response = await fetch(el.src, { signal: controller.signal });
      if (!response.ok) throw new Error("Tour download failed");
      const blob = await response.blob();
      if (controller.signal.aborted) return;
      localUrl.current = URL.createObjectURL(blob);
      el.src = localUrl.current;
      el.currentTime = request.seconds;
    } catch {
      if (!controller.signal.aborted) {
        setError(true);
        setPlaying(false);
      }
    } finally {
      if (pending.current === request) {
        pending.current = null;
        setLoading(false);
        if (localUrl.current && request.resume) play();
      }
    }
  }
  useEffect(() => {
    const el = video.current;
    if (location.hash === "#preview") {
      document
        .getElementById("preview")
        ?.scrollIntoView({ behavior: "instant" });
    }
    let started = false;
    let resume = false;
    let timer;
    const observer = new IntersectionObserver(
      ([entry]) => {
        clearTimeout(timer);
        if (
          entry.intersectionRatio >= 0.54 &&
          (resume ||
            (!started &&
              !matchMedia("(prefers-reduced-motion: reduce)").matches))
        ) {
          resume = false;
          started = true;
          play();
        }
        if (!entry.isIntersecting && !document.fullscreenElement) {
          timer = setTimeout(() => {
            if (document.fullscreenElement) return;
            if (pending.current?.resume) {
              pending.current.resume = false;
              setPlaying(false);
              resume = true;
            } else if (!el.paused && !el.ended) {
              resume = true;
              el.pause();
            }
          }, 450);
        }
      },
      { threshold: [0, 0.54] },
    );
    const onFull = () => setFull(document.fullscreenElement === player.current);
    const manual = () => {
      started = true;
      resume = false;
    };
    observer.observe(el);
    el.addEventListener("play", manual);
    document.addEventListener("fullscreenchange", onFull);
    return () => {
      clearTimeout(timer);
      pending.current?.controller.abort();
      pending.current = null;
      if (localUrl.current) URL.revokeObjectURL(localUrl.current);
      observer.disconnect();
      el.removeEventListener("play", manual);
      document.removeEventListener("fullscreenchange", onFull);
    };
  }, []);
  function expand() {
    if (full) document.exitFullscreen();
    else if (document.fullscreenEnabled) player.current.requestFullscreen();
    else video.current.webkitEnterFullscreen?.();
  }
  return (
    <div ref={player} className="film">
      <div className="chapters" role="group" aria-label="Tour chapters">
        {chapters.map(({ name, start }, i) => (
          <button
            type="button"
            key={name}
            aria-current={current === i ? "step" : undefined}
            onClick={() => seek(start, true)}
          >
            {name}
            <i
              style={{
                transform:
                  "scaleX(" +
                  Math.max(
                    0,
                    Math.min(
                      1,
                      (t - start) /
                        ((chapters[i + 1]?.start ?? closing) - start),
                    ),
                  ) +
                  ")",
              }}
            />
          </button>
        ))}
      </div>
      <button
        className="stage"
        aria-label={playing ? "Pause tour" : "Play tour"}
        onClick={toggle}
      >
        <video
          muted
          playsInline
          preload="metadata"
          ref={video}
          src="./hxscope-tour.mp4"
          onTimeUpdate={(e) => {
            if (!pending.current) setTime(e.currentTarget.currentTime);
          }}
          onEnded={() => setTime(duration)}
          onPlay={() => setPlaying(true)}
          onPause={() => {
            if (!pending.current) setPlaying(false);
          }}
          onError={() => setError(true)}
        />
        {loading && <span role="status">Loading video…</span>}
        {error && <span>Video unavailable</span>}
      </button>
      <div className="film-bar">
        <button onClick={toggle} aria-label={playing ? "Pause" : "Play"}>
          {playing ? (
            <Pause size={16} fill="currentColor" />
          ) : t >= duration ? (
            <RotateCcw size={17} />
          ) : (
            <Play size={15} fill="currentColor" />
          )}
        </button>
        <span>
          {time(t)} / {time(duration)}
        </span>
        <input
          type="range"
          min="0"
          max={duration}
          step="0.05"
          value={t}
          aria-label="Tour position"
          style={{ "--played": (100 * t) / duration + "%" }}
          onChange={(e) => seek(+e.target.value)}
        />
        {(document.fullscreenEnabled ||
          "webkitEnterFullscreen" in HTMLVideoElement.prototype) && (
          <button
            onClick={expand}
            aria-label={full ? "Exit fullscreen" : "Fullscreen"}
          >
            {full ? <Minimize size={17} /> : <Maximize size={17} />}
          </button>
        )}
        <a href="./demo.html" target="_blank" rel="noreferrer">
          Live Demo <ArrowUpRight size={14} />
        </a>
      </div>
      <div className="film-caption">{caption(t)}</div>
    </div>
  );
}
