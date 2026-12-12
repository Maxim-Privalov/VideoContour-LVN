#!/usr/bin/env bash
# Сквозная проверка: upload -> polling -> playback -> HLS через nginx -> заголовки -> права -> delete
# Запуск (из каталога deploy, стек поднят):  bash ../scripts/e2e.sh
set -euo pipefail
BASE=${BASE:-http://localhost}
JAR=$(mktemp); trap 'rm -f "$JAR" /tmp/e2e.mp4' EXIT

echo "== 0. тестовое видео 1280x720, 12 c"
ffmpeg -y -loglevel error -f lavfi -i testsrc=size=1280x720:rate=25:duration=12 \
  -f lavfi -i sine=frequency=440:duration=12 -c:v libx264 -pix_fmt yuv420p -c:a aac /tmp/e2e.mp4

echo "== 1. логин (заглушка: cookie session_user)"
curl -s -c "$JAR" -o /dev/null -d "username=alice&password=x" "$BASE/login"

echo "== 2. валидация должна отклонять"
code() { curl -s -o /dev/null -w '%{http_code}' -b "$JAR" "$@"; }
echo "txt под видом mp4 -> $(echo hello > /tmp/fake.mp4; code -F 'file=@/tmp/fake.mp4;type=video/mp4' $BASE/videos/upload) (ожидаем 400/415)"
echo ".exe              -> $(code -F 'file=@/tmp/e2e.mp4;filename=a.exe;type=video/mp4' $BASE/videos/upload) (ожидаем 415)"
echo "неверный type     -> $(code -F 'file=@/tmp/e2e.mp4;type=text/html' $BASE/videos/upload) (ожидаем 415)"
echo "без логина        -> $(curl -s -o /dev/null -w '%{http_code}' -F 'file=@/tmp/e2e.mp4;type=video/mp4' $BASE/videos/upload) (ожидаем 401)"

echo "== 3. нормальная загрузка"
RESP=$(curl -s -b "$JAR" -F 'file=@/tmp/e2e.mp4;type=video/mp4' $BASE/videos/upload)
echo "$RESP"
VID=$(echo "$RESP" | python3 -c 'import sys,json;print(json.load(sys.stdin)["video_id"])')

echo "== 4. ждём ready (до 3 минут)"
for i in $(seq 1 60); do
  ST=$(curl -s -b "$JAR" $BASE/videos/$VID)
  S=$(echo "$ST" | python3 -c 'import sys,json;print(json.load(sys.stdin)["status"])')
  echo "  [$i] $S"; [ "$S" = ready ] && break; [ "$S" = failed ] && { echo "$ST"; exit 1; }; sleep 3
done
echo "$ST"

echo "== 5. playback + плейлисты + сегмент через nginx"
PL=$(curl -s -b "$JAR" $BASE/videos/$VID/playback | python3 -c 'import sys,json;print(json.load(sys.stdin)["playlist_url"])')
echo "playlist: $PL"
curl -s -b "$JAR" "$BASE$PL" | tee /tmp/master.m3u8
SUB=$(grep -v '^#' /tmp/master.m3u8 | head -1)
SEG=$(curl -s -b "$JAR" "$BASE${PL%master.m3u8}$SUB" | grep -v '^#' | head -1)
SEGURL="${PL%master.m3u8}${SUB%index.m3u8}$SEG"
echo "-- заголовки сегмента (1-й и 2-й запрос: MISS -> HIT):"
curl -sI -b "$JAR" "$BASE$SEGURL" | grep -iE '^HTTP|content-type|cache-control|nosniff|x-cache'
curl -sI -b "$JAR" "$BASE$SEGURL" | grep -iE 'x-cache'

echo "== 6. права"
echo "сегмент без cookie -> $(curl -s -o /dev/null -w '%{http_code}' $BASE$SEGURL) (ожидаем 401)"
curl -s -c /tmp/bob.jar -o /dev/null -d "username=bob&password=x" $BASE/login
echo "сегмент от bob (чужой private) -> $(curl -s -o /dev/null -w '%{http_code}' -b /tmp/bob.jar $BASE$SEGURL) (ожидаем 403)"
echo "/internal/hls-auth снаружи -> $(curl -s -o /dev/null -w '%{http_code}' $BASE/internal/hls-auth) (ожидаем 404)"

echo "== 7. удаление"
echo "DELETE -> $(code -X DELETE $BASE/videos/$VID) (ожидаем 204)"
sleep 3
echo "GET после удаления -> $(code $BASE/videos/$VID) (ожидаем 404)"
echo "OK. Страница плеера: $BASE/watch/<id> (загрузите ещё видео и откройте в браузере)"
