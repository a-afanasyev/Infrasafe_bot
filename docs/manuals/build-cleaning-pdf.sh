#!/bin/bash
# Сборка PDF-инструкций по уборке: скриншоты настоящих экранов на образцовых данных + pandoc + Chrome.
#
#   1) в другом окне:  cd frontend && VITE_BRAND=profk VITE_CLEANING_ENABLED=true npx vite --port 5199 --strictPort
#   2) docs/manuals/build-cleaning-pdf.sh            # скриншоты + PDF
#      docs/manuals/build-cleaning-pdf.sh pdf        # только PDF из готовых картинок
#
# Экраны рисует стенд frontend/preview/cleaning-manual.tsx (страницы модуля, ответы API подменены).
# Нужны: Google Chrome, pandoc.
set -euo pipefail
cd "$(dirname "$0")"
CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
BASE="${PREVIEW_URL:-http://127.0.0.1:5199/uk/preview-cleaning-manual.html}"
IMG=img/cleaning
mkdir -p "$IMG"

shot() {  # shot <файл> <экран> <язык> <ширина> <высота> [флаги chrome…]
  local file=$1 screen=$2 lng=$3 width=$4 height=$5; shift 5
  "$CHROME" --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor=2 \
    --window-size="${width},${height}" --virtual-time-budget=9000 "$@" \
    --screenshot="$PWD/$IMG/$file" "${BASE}?s=${screen}&lng=${lng}" >/dev/null 2>&1
  echo "  $file"
}

if [ "${1:-all}" != "pdf" ]; then
  echo "== скриншоты"
  shot manager-plan.png     plan     ru 1280 1080
  shot manager-staff.png    staff    ru 1280 720
  shot manager-control.png  control  ru 1280 1130
  shot manager-task.png     task     ru 1280 1160
  shot resident-home.png    home     ru 1280 240
  shot resident-overview.png overview ru 1280 1050
  # Телефонные экраны — 500 px: уже headless Chrome окно не делает (кадр обрезался бы справа).
  shot resident-app.png     resident-app ru 500 1010
  for lng in ru uz; do
    shot "cleaner-list.$lng.png"     twa-list     "$lng" 500 520
    shot "cleaner-entrance.$lng.png" twa-entrance "$lng" 500 850
    shot "cleaner-camera.$lng.png"   twa-camera   "$lng" 500 900
  done
fi

echo "== PDF"
pdf() {  # pdf <имя без расширения> <язык> <заголовок>
  local name=$1 lang=$2 title=$3
  pandoc "$name.md" --from gfm+implicit_figures --to html5 --standalone --metadata "title=$title" --metadata "lang=$lang" \
    --css manual.css --embed-resources --resource-path=. -o "/tmp/$name.html" 2>/dev/null
  "$CHROME" --headless=new --disable-gpu --no-pdf-header-footer --print-to-pdf="$PWD/$name.pdf" "file:///tmp/$name.html" >/dev/null 2>&1
  echo "  $name.pdf"
}
pdf cleaning-manager    ru "Уборка подъездов — инструкция менеджера"
pdf cleaning-cleaner    ru "Уборка подъездов — инструкция уборщицы"
pdf cleaning-cleaner.uz uz "Yo'laklarni tozalash — farrosh uchun qo'llanma"
