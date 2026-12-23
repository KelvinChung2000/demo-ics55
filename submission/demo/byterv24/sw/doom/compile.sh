#!/usr/bin/env bash
set -euo pipefail
here=$(dirname "$0") doom=$1 out=$2 clang=$3 lld=$4
flags="--target=riscv32-unknown-elf -march=rv32e_zmmul -mabi=ilp32e -O2 -w -ffreestanding -ffixed-x5 -fno-jump-tables
    -ffunction-sections -fdata-sections -I$here/include -I$here -I$doom
    -DNORMALUNIX -DCMAP256 -DDOOMGENERIC_RESX=320 -DDOOMGENERIC_RESY=200 ${5:-}"
mkdir -p "$out"
compile() {
    local name extra=-fbuiltin
    name=$(basename "$1" .c)
    [[ $name == libc ]] && extra=-fno-builtin
    [[ $name == r_draw ]] && extra+=" -DR_DrawColumn=R_DrawColumnReference -DR_DrawSpan=R_DrawSpanReference"
    [[ $name == r_main ]] && extra+=" -DR_InitData=R_InitDataAligned"
    [[ $name == i_video ]] && extra+=" -DI_FinishUpdate=I_FinishUpdateReference"
    { cat "$here/mulh.inc"; "$clang" $flags $extra -S "$1" -o - | python3 "$here/fuse.py"; } | "$clang" $flags -x assembler -c - -o "$out/$name.o"
}
export -f compile
export here out clang flags
{
    sed -n 's/^SRC_DOOM = //p' "$doom/Makefile" | tr ' ' '\n' | sed '/^$/d; /doomgeneric_xlib/d; /w_file_stdc/d; /m_fixed/d; s|\(.*\)\.o|'"$doom"'/\1.c|'
    ls "$here"/*.c
} | xargs -P 8 -I{} bash -euo pipefail -c 'compile {}'
for name in crt0 mulh pixels; do "$clang" $flags -c "$here/$name.S" -o "$out/$name.o"; done
"$lld" -T "$here/link.ld" --gc-sections "$out"/*.o -Map "$out/doom.map" -o "$out/doom.elf"
"$lld" -T "$here/link.ld" --gc-sections --oformat binary "$out"/*.o -o "$out/doom.bin"
