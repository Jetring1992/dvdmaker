#!/bin/sh
# Download the menu fonts (all SIL Open Font License or Apache 2.0) from the Google Fonts repo.
set -eu
DEST="${1:-/usr/share/fonts/dvdmaker}"
BASE="https://raw.githubusercontent.com/google/fonts/main"
mkdir -p "$DEST"
fetch() { curl -fsSL -o "$DEST/$2" "$BASE/$1"; }
fetch "ofl/inter/Inter%5Bopsz,wght%5D.ttf"                  "Inter[opsz,wght].ttf"
fetch "ofl/oswald/Oswald%5Bwght%5D.ttf"                      "Oswald[wght].ttf"
fetch "ofl/bebasneue/BebasNeue-Regular.ttf"                  "BebasNeue-Regular.ttf"
fetch "ofl/playfairdisplay/PlayfairDisplay%5Bwght%5D.ttf"    "PlayfairDisplay[wght].ttf"
fetch "ofl/cinzel/Cinzel%5Bwght%5D.ttf"                      "Cinzel[wght].ttf"
fetch "ofl/caveat/Caveat%5Bwght%5D.ttf"                      "Caveat[wght].ttf"
fetch "ofl/fredoka/Fredoka%5Bwdth,wght%5D.ttf"               "Fredoka[wdth,wght].ttf"
fetch "ofl/pressstart2p/PressStart2P-Regular.ttf"            "PressStart2P-Regular.ttf"
fetch "apache/specialelite/SpecialElite-Regular.ttf"         "SpecialElite-Regular.ttf"
curl -fsSL -o "$DEST/OFL.txt" "$BASE/ofl/inter/OFL.txt"
echo "fonts installed in $DEST"
