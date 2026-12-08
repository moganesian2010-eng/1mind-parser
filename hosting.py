import logging
import os
from urllib.parse import urlsplit

from server import make_application


def hosted_origins():
    origins = []
    for key in ("ONE_MIND_PUBLIC_ORIGIN", "RENDER_EXTERNAL_URL"):
        value = os.getenv(key, "").strip()
        if not value:
            continue
        url = urlsplit(value)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.path not in ("", "/") or url.query or url.fragment):
            raise SystemExit(f"{key} must be an HTTPS address such as https://search.example.com")
        domain = url.hostname.encode("idna").decode("ascii")
        authority = f"[{domain}]" if ":" in domain else domain
        if url.port not in (None, 443):
            authority += f":{url.port}"
        origins.append(f"https://{authority}")
    if not origins:
        raise SystemExit("Set ONE_MIND_PUBLIC_ORIGIN to the HTTPS address of the site")
    return origins


def site_password():
    password = os.getenv("ONE_MIND_SITE_PASSWORD", "")
    if len(password.strip()) < 12:
        raise SystemExit("Set ONE_MIND_SITE_PASSWORD to a password of at least 12 characters")
    return password


application = make_application(hosted_origins(), site_password())


if __name__ == "__main__":
    from waitress import serve

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    serve(application, host=os.getenv("ONE_MIND_BIND_HOST", "0.0.0.0"),
          port=int(os.getenv("PORT", "8000")), threads=4,
          max_request_body_size=8192, max_request_header_size=16384)
