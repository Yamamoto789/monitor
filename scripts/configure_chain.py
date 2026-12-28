"""Allow an operator-approved, public CORS feed. Never put credentials in Pages."""

import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from zipfile import ZipFile, ZIP_DEFLATED


def configure(html: str, url: str) -> str:
    if not url:
        return html
    # Only a public HTTPS path. No interpolation of arbitrary CSP, query strings or tokens.
    if not re.fullmatch(
        r"https://(?:[a-z0-9-]+\.)+[a-z]{2,}/[a-zA-Z0-9_./-]+\.(?:json|csv)", url
    ):
        raise ValueError(
            "Expected a public HTTPS .json or .csv path without credentials or query"
        )
    domain = urlsplit(url).hostname
    policy = "connect-src 'self';"
    if "connect-src 'self' https://demo.dxfeed.com;" in html:
        policy = "connect-src 'self' https://demo.dxfeed.com;"
    if html.count(policy) != 1 or html.count("</head>") != 1:
        raise ValueError("Unexpected template")
    return html.replace(policy, f"{policy[:-1]} https://{domain};").replace(
        "</head>", f'<meta name="spx-public-feed" content="{url}">\n  </head>'
    )


def package(root: Path) -> None:
    with ZipFile(root / "docs/occ-monitor.zip", "w", compression=ZIP_DEFLATED) as bundle:
        for name in ("manifest.json", "worker.js", "bridge.js"):
            bundle.write(root / "extension/occ" / name, arcname=name)


if __name__ == "__main__":
    package(Path(__file__).resolve().parents[1])
    page = Path(__file__).resolve().parents[1] / "docs/index.html"
    page.write_text(configure(page.read_text(), os.getenv("SPX_PUBLIC_FEED_URL", "")))
