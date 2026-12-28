#!/usr/bin/env bash
# Build the Antinode Web UI and generate a native macOS Antinode.app bundle.
# Double-click Antinode.app (or drag it to /Applications or your Dock) to launch
# Antinode in a native macOS window via pywebview (WKWebView, no browser chrome).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "==> Building Web UI (ui/dist)"
(cd ui && npm run build)

PY="$ROOT/.venv/bin/python"
if [ ! -x "$PY" ]; then
  echo "ERROR: $PY not found. Run 'python3 install.py' first." >&2
  exit 1
fi

if ! "$PY" -c "import webview" >/dev/null 2>&1; then
  echo "==> Installing pywebview into .venv"
  uv pip install --python "$PY" pywebview
fi

echo "==> Generating Antinode.app"
APP="$("$PY" -c "
import os
from corrector import desktop
print(desktop.make_macos_app(os.getcwd(), '$PY', mode='web'))
")"

# Replace the #!/bin/sh launcher with a native Mach-O Objective-C binary so macOS TCC
# properly attributes Microphone permissions to Antinode.app and shows the permission prompt.
if command -v clang >/dev/null 2>&1; then
  TMP_M="$(mktemp /tmp/antinode_launcher.XXXXXX.m)"
  cat > "$TMP_M" <<EOF
#import <Foundation/Foundation.h>
#import <AVFoundation/AVFoundation.h>
#include <fcntl.h>
#include <unistd.h>

int main(int argc, char **argv) {
    @autoreleasepool {
        AVAuthorizationStatus st = [AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeAudio];
        if (st == AVAuthorizationStatusNotDetermined) {
            dispatch_semaphore_t sem = dispatch_semaphore_create(0);
            [AVCaptureDevice requestAccessForMediaType:AVMediaTypeAudio completionHandler:^(BOOL granted) {
                (void)granted;
                dispatch_semaphore_signal(sem);
            }];
            dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(60 * NSEC_PER_SEC)));
        }
    }
    chdir("$ROOT");
    const char *home = getenv("HOME");
    if (home) {
        char logpath[1024];
        snprintf(logpath, sizeof(logpath), "%s/Library/Logs/Antinode.log", home);
        int fd = open(logpath, O_WRONLY | O_CREAT | O_APPEND, 0644);
        if (fd >= 0) { dup2(fd, STDERR_FILENO); close(fd); }
    }
    char *args[] = { "$PY", "-m", "corrector.web_app", "--port", "0", NULL };
    execv(args[0], args);
    return 1;
}
EOF
  clang -O2 -fobjc-arc -framework Foundation -framework AVFoundation "$TMP_M" -o "$APP/Contents/MacOS/Antinode"
  rm -f "$TMP_M"
fi

codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || true
echo "Done: $APP"
echo "Double-click Antinode.app or drag it to /Applications."
