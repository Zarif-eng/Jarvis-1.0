#!/bin/bash
# Build JarvisVoice.app. No Xcode project, no Homebrew — just the command line
# tools, which is all this machine has.
#
# The app bundle is not a nicety. A bare executable that touches speech
# recognition is killed by TCC no matter how it is signed, so the binary has to
# live inside a signed bundle and be launched through LaunchServices.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
app="$here/build/JarvisVoice.app"
macos_dir="$app/Contents/MacOS"

rm -rf "$app"
mkdir -p "$macos_dir"
cp "$here/Info.plist" "$app/Contents/Info.plist"

echo "compiling…"
# main.swift last: swiftc treats it as the entry point, and top-level code is
# only allowed in a file with that name.
swiftc -O \
    -target arm64-apple-macos13.0 \
    -o "$macos_dir/JarvisVoice" \
    "$here/Sources/BrainClient.swift" \
    "$here/Sources/Speaker.swift" \
    "$here/Sources/Listener.swift" \
    "$here/Sources/VoiceLoop.swift" \
    "$here/Sources/main.swift"

# Ad-hoc signing is enough for a local build; TCC needs a stable code identity,
# not a paid one. Re-signing after any change to the bundle is mandatory —
# an edited bundle with a stale signature is refused outright.
echo "signing…"
codesign --force --sign - --identifier com.zarif.jarvis.voice "$app"

echo
echo "built $app"
echo
echo "Start the brain first, in another terminal:"
echo "    ./.venv/bin/python -m jarvis.voice"
echo
echo "Then launch the app — via open, never by running the binary:"
echo "    open -a \"$app\""
