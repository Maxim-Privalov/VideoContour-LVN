document.addEventListener("DOMContentLoaded", () => {
  const videoId = document.currentScript?.dataset.videoId
    || document.querySelector("script[data-video-id]").dataset.videoId;
  const video = document.getElementById("player");
  const statusEl = document.getElementById("player-status");
  const metaEl = document.getElementById("player-meta");

  const STATUS_TEXT = {
    uploaded: "Видео загружено, ждёт очереди…",
    queued: "В очереди на обработку…",
    processing: "Идёт транскодирование…",
  };

  function start(playlistUrl, info) {
    statusEl.style.display = "none";
    video.style.display = "block";
    metaEl.textContent = `Качество: ${info.renditions.map(h => h + "p").join(", ")} · ${Math.round(info.duration_sec)} с`;

    if (window.Hls && Hls.isSupported()) {
      const hls = new Hls({ enableWorker: false });
      hls.on(Hls.Events.ERROR, (_, data) => {
        if (data.fatal) { statusEl.style.display = "block"; statusEl.textContent = `Ошибка воспроизведения: ${data.details}`; }
      });
      hls.loadSource(playlistUrl);
      hls.attachMedia(video);
    } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = playlistUrl;
    } else {
      statusEl.textContent = "Браузер не поддерживает HLS";
    }
  }

  async function poll() {
    const r = await fetch(`/videos/${videoId}/playback`, { credentials: "same-origin" });
    if (r.status === 200) { const data = await r.json(); return start(data.playlist_url, data); }
    if (r.status === 409) {
      const { detail } = await r.json();
      if (detail.status === "failed") {
        statusEl.textContent = `Обработка не удалась: ${detail.error || "неизвестная ошибка"}`;
        return;
      }
      statusEl.textContent = STATUS_TEXT[detail.status] || detail.status;
      return setTimeout(poll, 3000);
    }
    statusEl.textContent = r.status === 404 ? "Видео не найдено или нет доступа" : `Ошибка ${r.status}`;
  }
  poll();
});
