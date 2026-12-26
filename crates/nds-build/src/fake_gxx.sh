#!/bin/sh
# A compiler for the tests, version @VERSION@. An "object" is the bytes of all it was made of, so that two objects
# are the same only when a real compiler would have had the same to read; a "program" is @HERE@/template.elf with
# the sum of its objects and libraries as its last 64 bytes. What it does is a line of @HERE@/calls:
# "compile a.cpp", "fail a.cpp" (there is a @HERE@/fail-a.cpp), "hold a.cpp" (it waits while @HERE@/hold is there), "link".
here='@HERE@'
if [ "$1" = --version ]; then echo "fake g++ @VERSION@"; exit 0; fi
for a; do
    case "$before" in -o) out=$a;; -c) src=$a;; -MF) deps=$a;; esac
    case "$a" in
        -I*) inc=${a#-I};;
        -O*) opt=$a;;
        -L*) lib=${a#-L};;
        -Wl,-Map=*) map=${a#-Wl,-Map=};;
        @*) list=${a#@};;
    esac
    before=$a
done
if [ -n "$src" ]; then
    name=${src##*/}
    if [ -e "$here/hold" ]; then
        echo "hold $name" >> "$here/calls"
        while [ -e "$here/hold" ]; do sleep 0.02; done
    fi
    if [ -e "$here/fail-$name" ]; then
        echo "fail $name" >> "$here/calls"
        echo "$name: made to fail" >&2
        exit 1
    fi
    # the source and each header it names in quotes, beside it or in the -I folder, once
    awk -v src="$src" -v inc="$inc" -v out="$out" -v deps="$deps" -v head="@VERSION@ $opt" '
        function there(p,   x, r) { r = (getline x < p) >= 0; close(p); return r }
        function take(p,   x, n, list, k, dir, q) {
            if (p in seen) return
            seen[p] = 1
            q = p; gsub(/ /, "\\ ", q); printf " %s", q > deps
            while ((getline x < p) > 0) {
                print x > out
                if (x ~ /^#include "/) { split(x, list, "\""); more[p, ++n] = list[2] }
            }
            close(p)
            dir = p; sub(/[^\/]*$/, "", dir)
            for (k = 1; k <= n; k++) {
                if (there(dir more[p, k])) take(dir more[p, k])
                else if (there(inc "/" more[p, k])) take(inc "/" more[p, k])
            }
        }
        BEGIN { print head > out; printf "object:" > deps; take(src); printf "\n" > deps }' || exit 1
    echo "compile $name" >> "$here/calls"
    exit 0
fi
echo link >> "$here/calls"
sum=$({ sed 's/^"//; s/"$//' "$list" | while read -r o; do cat "$o" || echo "no $o"; done; cat "$lib"/lib*.a; } | sha256sum)
cp "$here/template.elf" "$out" && printf '%.64s' "$sum" >> "$out"
echo "a map" > "$map"
