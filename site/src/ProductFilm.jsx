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
  const [t, setTime] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [full, setFull] = useState(false);
  const [error, setError] = useState(false);
  const current =
    t >= closing ? -1 : chapters.findLastIndex((c) => c.start <= t);
  const play = () => {
    video.current.play().catch((event) => {
      if (event.name === "NotSupportedError") setError(true);
    });
  };
  const toggle = () => (video.current.paused ? play() : video.current.pause());
  function seek(seconds) {
    video.current.currentTime = seconds;
    setTime(seconds);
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
            if (!el.paused && !el.ended && !document.fullscreenElement) {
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
            onClick={() => {
              seek(start);
              play();
            }}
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
          onTimeUpdate={(e) => setTime(e.currentTarget.currentTime)}
          onEnded={() => setTime(duration)}
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
          onError={() => setError(true)}
        />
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
