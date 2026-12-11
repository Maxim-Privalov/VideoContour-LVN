document.addEventListener("DOMContentLoaded", () => {
  const btn = document.getElementById("pulse-btn");
  const statusText = document.getElementById("status-text");
  let clicks = 0;

  statusText.textContent = "Статика загружена, скрипт готов.";

  btn.addEventListener("click", () => {
    clicks += 1;
    const now = new Date().toLocaleTimeString("ru-RU");
    statusText.textContent = `Клик #${clicks} обработан в ${now}`;
  });
});