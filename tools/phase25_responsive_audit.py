"""Capture and measure the Phase 2.5 responsive validation matrix locally."""
from __future__ import annotations

import argparse
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw


VIEWPORTS = {
    "320": (320, 568),
    "360": (360, 640),
    "390": (390, 844),
    "430": (430, 932),
    "768": (768, 1024),
    "desktop": (1440, 1000),
}

VIEWS = {
    "privacy": "/privacy-policy",
    "terms": "/terms-of-service",
    "deletion": "/data-deletion",
    "deletion-status": "/data-deletion/status?code=responsive-test-code",
    "instant-loading": "/instant-games/facebook/?preview=loading",
    "instant-registration": "/instant-games/facebook/?preview=registration",
    "instant-linking": "/instant-games/facebook/?preview=linking",
    "instant-error": "/instant-games/facebook/?preview=error",
    "instant-lobby": "/instant-games/facebook/?preview=lobby",
    "instant-staging-test": "/instant-games/facebook/?preview=staging-test",
    "instant-game": "/instant-games/facebook/?preview=game",
}

METRICS_EXPRESSION = r"""
(() => {
  const root = document.documentElement;
  const body = document.body;
  const visible = element => {
    const style = getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' &&
      !element.hidden && rect.width > 0 && rect.height > 0;
  };
  const describe = element => {
    const rect = element.getBoundingClientRect();
    return {
      tag: element.tagName.toLowerCase(),
      id: element.id || null,
      text: (element.innerText || element.getAttribute('aria-label') || '')
        .trim().replace(/\s+/g, ' ').slice(0, 80),
      left: Math.round(rect.left * 10) / 10,
      top: Math.round(rect.top * 10) / 10,
      right: Math.round(rect.right * 10) / 10,
      bottom: Math.round(rect.bottom * 10) / 10,
      width: Math.round(rect.width * 10) / 10,
      height: Math.round(rect.height * 10) / 10,
    };
  };
  const interactive = [...document.querySelectorAll(
    'a, button, input, select, textarea, [role="button"]'
  )].filter(visible);
  const clippedInteractive = interactive.filter(element => {
    const rect = element.getBoundingClientRect();
    return rect.left < -1 || rect.right > innerWidth + 1;
  }).map(describe);
  const fixedElements = [...document.querySelectorAll('*')].filter(element =>
    visible(element) && ['fixed', 'sticky'].includes(getComputedStyle(element).position)
  ).map(describe);
  const overflowingText = [...document.querySelectorAll('h1,h2,h3,p,a,button,label,strong,span')]
    .filter(element => visible(element) && element.scrollWidth > element.clientWidth + 1)
    .map(describe).slice(0, 20);
  return {
    title: document.title,
    viewport: {width: innerWidth, height: innerHeight},
    document: {
      clientWidth: root.clientWidth,
      scrollWidth: Math.max(root.scrollWidth, body ? body.scrollWidth : 0),
      scrollHeight: Math.max(root.scrollHeight, body ? body.scrollHeight : 0),
    },
    horizontalOverflow: Math.max(root.scrollWidth, body ? body.scrollWidth : 0) > innerWidth + 1,
    clippedInteractive,
    fixedElements,
    overflowingText,
    interactiveCount: interactive.length,
  };
})()
"""


class AuditProxy(BaseHTTPRequestHandler):
    upstream = ""

    def log_message(self, _format: str, *_args) -> None:
        return

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/__audit":
            query = parse_qs(parsed.query)
            target = query.get("path", ["/"])[0]
            width = max(1, int(query.get("width", ["320"])[0]))
            height = max(1, int(query.get("height", ["568"])[0]))
            wait_for = query.get("wait_for", [""])[0]
            source = f"""<!doctype html>
<meta charset="utf-8"><style>
html,body{{margin:0;width:{width}px;height:{height}px;overflow:hidden}}
#target{{position:fixed;inset:0;width:{width}px;height:{height}px;border:0}}
#result{{display:none}}
</style>
<iframe id="target" src={json.dumps(target)}></iframe><pre id="result"></pre>
<script>
const frame = document.getElementById('target');
frame.addEventListener('load', () => {{
  const capture = () => {{
  try {{
    const metrics = frame.contentWindow.eval({json.dumps(METRICS_EXPRESSION)});
    document.getElementById('result').textContent = JSON.stringify(metrics);
    document.title = 'AUDIT_READY';
  }} catch (error) {{
    document.getElementById('result').textContent = JSON.stringify({{error:String(error)}});
    document.title = 'AUDIT_ERROR';
  }}
  }};
  const selector = {json.dumps(wait_for)};
  if (!selector) {{ capture(); return; }}
  let attempts = 0;
  const timer = setInterval(() => {{
    if (frame.contentDocument.querySelector(selector)) {{ clearInterval(timer); capture(); }}
    else if (++attempts >= 80) {{ clearInterval(timer); document.getElementById('result').textContent = JSON.stringify({{error:'Expected UI state did not render'}}); }}
  }}, 25);
}});
</script>""".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(source)))
            self.end_headers()
            self.wfile.write(source)
            return
        headers = {
            "Accept-Encoding": "identity",
            "User-Agent": "Phase25ResponsiveAudit/1.0",
        }
        if self.headers.get('Authorization') and urlsplit(self.upstream).hostname in {'127.0.0.1', 'localhost'}:
            headers['Authorization'] = self.headers['Authorization']
        request = Request(self.upstream.rstrip("/") + self.path, headers=headers)
        try:
            with urlopen(request, timeout=15) as response:
                body = response.read()
                content_type = response.headers.get("Content-Type", "application/octet-stream")
                if "text/html" in content_type:
                    body = re.sub(
                        rb'<script\s+src="https://connect\.facebook\.net/[^\"]+"\s*></script>',
                        b"", body,
                    )
                    body = body.replace(b"https://umshova.games/", b"/")
                    body = body.replace(b"https://staging.umshova.games/", b"/")
                    # The local screenshot proxy handles HTTP only. Keep the
                    # authenticated Arena state fetch while avoiding a hanging
                    # Socket.IO long-poll through the capture proxy.
                    if parsed.path.startswith('/instant-games/facebook/arena/'):
                        body = re.sub(rb'<script\s+src="[^\"]*socket\.io\.min\.js[^\"]*"\s*></script>', b'', body)
                self.send_response(response.status)
                self.send_header(
                    "Content-Type", content_type,
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        except Exception as error:
            body = str(error).encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


def render_check(
    chrome: Path, profile_root: str, audit_url: str, screenshot_path: Path,
    width: int, height: int,
) -> dict:
    profile = tempfile.mkdtemp(prefix="capture-", dir=profile_root)
    command = [
        str(chrome), "--headless=new", f"--user-data-dir={profile}",
        "--disable-breakpad", "--disable-crash-reporter",
        "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
        "--no-sandbox", "--disable-gpu-shader-disk-cache",
        "--disable-features=Vulkan,SkiaGraphite",
        "--no-first-run", "--no-default-browser-check", "--force-device-scale-factor=1",
        f"--window-size={width},{height}", f"--screenshot={screenshot_path.resolve()}",
        "--dump-dom", "--virtual-time-budget=3000", audit_url,
    ]
    completed = subprocess.run(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    if completed.returncode:
        raise RuntimeError(completed.stderr[-2000:])
    match = re.search(r'<pre id="result"[^>]*>(.*?)</pre>', completed.stdout, re.DOTALL)
    if not match or not match.group(1).strip():
        raise RuntimeError(f"Audit result was missing from Chrome DOM output: {completed.stdout[-1000:]}")
    metrics = json.loads(html.unescape(match.group(1)))
    if "error" in metrics:
        raise RuntimeError(metrics["error"])
    return metrics


def make_contact_sheet(output_dir: Path, viewport_name: str, screenshots: list[Path]) -> None:
    thumb_width = 300
    label_height = 30
    gap = 16
    thumbs = []
    for path in screenshots:
        image = Image.open(path).convert("RGB")
        ratio = thumb_width / image.width
        thumb = image.resize((thumb_width, max(1, int(image.height * ratio))))
        thumbs.append((path.stem, thumb))
    columns = 4
    rows = (len(thumbs) + columns - 1) // columns
    cell_height = max(image.height for _, image in thumbs) + label_height
    sheet = Image.new(
        "RGB", (columns * (thumb_width + gap) + gap, rows * (cell_height + gap) + gap), "#111827",
    )
    draw = ImageDraw.Draw(sheet)
    for index, (label, image) in enumerate(thumbs):
        column, row = index % columns, index // columns
        x = gap + column * (thumb_width + gap)
        y = gap + row * (cell_height + gap)
        draw.text((x, y), label, fill="white")
        sheet.paste(image, (x, y + label_height))
    sheet.save(output_dir / f"contact-sheet-{viewport_name}.jpg", quality=88)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:5012")
    parser.add_argument("--output", type=Path, default=Path("artifacts/phase2_5_ui"))
    parser.add_argument("--view", choices=VIEWS)
    parser.add_argument("--path", help="Override the selected view with a local fixture path")
    parser.add_argument("--wait-for", default="", help="Wait for this CSS selector before measuring")
    parser.add_argument("--height-offset", type=int, default=0, help="Reserve vertical space for the outer game toolbar")
    parser.add_argument("--viewport", choices=VIEWPORTS)
    parser.add_argument(
        "--chrome", type=Path,
        default=Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    )
    args = parser.parse_args()
    if args.path and (not args.view or urlsplit(args.base_url).hostname not in {'127.0.0.1', 'localhost'}):
        parser.error('--path requires --view and a local base URL')
    args.output.mkdir(parents=True, exist_ok=True)
    results = []
    selected_viewports = {
        name: (size[0], max(1, size[1] - args.height_offset)) for name, size in VIEWPORTS.items()
        if not args.viewport or name == args.viewport
    }
    selected_views = {
        name: args.path or path for name, path in VIEWS.items()
        if not args.view or name == args.view
    }
    screenshots_by_viewport = {name: [] for name in selected_viewports}
    AuditProxy.upstream = args.base_url
    server = ThreadingHTTPServer(("127.0.0.1", 0), AuditProxy)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    proxy_origin = f"http://127.0.0.1:{server.server_port}"
    with tempfile.TemporaryDirectory(
        prefix="phase25-chrome-", ignore_cleanup_errors=True,
    ) as profile:
        try:
            for viewport_name, (width, height) in selected_viewports.items():
                for view_name, path in selected_views.items():
                    screenshot_path = args.output / f"verified-{view_name}-{viewport_name}.png"
                    audit_url = (
                        f"{proxy_origin}/__audit?path={quote(path, safe='')}"
                        f"&width={width}&height={height}"
                        f"&wait_for={quote(args.wait_for, safe='')}"
                    )
                    metrics = render_check(
                        args.chrome, profile, audit_url, screenshot_path, width, height,
                    )
                    screenshots_by_viewport[viewport_name].append(screenshot_path)
                    results.append({
                        "view": view_name,
                        "url": args.base_url.rstrip("/") + path.split('#', 1)[0],
                        "viewportName": viewport_name,
                        **metrics,
                    })
        finally:
            server.shutdown()
            server.server_close()
    for viewport_name, screenshots in screenshots_by_viewport.items():
        make_contact_sheet(args.output, viewport_name, screenshots)
    audit_path = args.output / "responsive-audit.json"
    audit_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    failures = [
        result for result in results
        if result["horizontalOverflow"] or result["clippedInteractive"]
    ]
    print(json.dumps({
        "checks": len(results), "failures": len(failures), "audit": str(audit_path),
        "failureDetails": failures,
    }, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
