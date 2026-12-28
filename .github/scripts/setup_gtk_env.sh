#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: Copyright 2026 samuelm333

# Make the tests run in the GNOME SDK runtime's Python, with its GTK and PyGObject.
#
# Usage: setup_gtk_env.sh
#
# The CI image's Python version can differ from the runtime's, so the runtime's
# `gi` cannot always be loaded into the image's Python. This script puts a
# `python3` first on PATH that starts the runtime's interpreter, which Meson then
# uses for the tests. Tools installed in the image, such as blueprint-compiler,
# name their own interpreter and keep using the image's.
#
# The runtime's glibc is left out of the library path. The interpreter starts
# with the image's dynamic loader, which crashes when it is paired with the libc
# of another glibc version.

set -euo pipefail

runtime=/var/lib/flatpak/runtime/org.gnome.Sdk/x86_64/50/active/files
interpreter="$runtime/bin/python3.13"

if [[ -z "${GITHUB_ENV:-}" || -z "${GITHUB_PATH:-}" ]]; then
  echo "error: GITHUB_ENV or GITHUB_PATH is not set; run this script from a GitHub Actions step" >&2
  exit 1
fi

if [[ ! -x "$interpreter" ]]; then
  echo "error: Python not found in the GNOME SDK runtime at $interpreter" >&2
  exit 1
fi

libs="$(mktemp -d)"
for lib in "$runtime"/lib/x86_64-linux-gnu/*.so*; do
  case "${lib##*/}" in
    ld-linux* | libc.so* | libm.so* | libmvec.so* | libpthread.so* | libdl.so* | \
      librt.so* | libresolv.so* | libutil.so* | libanl.so* | libnsl.so* | \
      libnss_* | libthread_db.so* | libBrokenLocale.so* | libc_malloc_debug.so*) ;;
    *) ln -s "$lib" "$libs/" ;;
  esac
done

site="$(mktemp -d)"
bin="$(mktemp -d)"
cat > "$bin/python3" <<EOF
#!/bin/sh
export LD_LIBRARY_PATH="$libs"
export PYTHONPATH="$site"
exec "$interpreter" "\$@"
EOF
chmod +x "$bin/python3"

# Pillow is not part of the runtime.
uv pip install --quiet --python "$bin/python3" --target "$site" pillow

"$bin/python3" -c "import cairo, gi, PIL"

echo "$bin" >> "$GITHUB_PATH"
echo "LD_LIBRARY_PATH=/app/lib" >> "$GITHUB_ENV"
echo "Using Python, GTK and PyGObject from $runtime"
