"""Third-party resource control (US-07).

Blocking is expressed as URL regular expressions passed to ``context.route``.
Playwright evaluates route patterns in the driver, so *only matching* requests
are intercepted - unrelated requests never round-trip to Python (a catch-all
``**/*`` handler would add latency to every request on the page).

GA4, GTM, gtag and first-party application JavaScript are never blocked: the
``never_block`` guard is applied inside the pattern itself (negative lookahead)
and again in the handler.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

NEVER_BLOCK = [
    r"googletagmanager\.com", r"google-analytics\.com", r"analytics\.google\.com", r"/g/collect", r"/gtm\.js",
    r"/gtag/js", r"tagmanager\.google\.com",
]
AD_HOSTS = [
    r"doubleclick\.net", r"googlesyndication\.com", r"googleadservices\.com", r"adservice\.google\.",
    r"amazon-adsystem\.com", r"adnxs\.com", r"criteo\.(com|net)", r"taboola\.com", r"outbrain\.com",
    r"pubmatic\.com", r"rubiconproject\.com", r"openx\.net", r"casalemedia\.com", r"moatads\.com",
    r"scorecardresearch\.com", r"quantserve\.com", r"adsrvr\.org", r"hotjar\.com", r"clarity\.ms",
    r"fullstory\.com", r"mouseflow\.com", r"crazyegg\.com", r"connect\.facebook\.net", r"bat\.bing\.com",
    r"snap\.licdn\.com", r"ads-twitter\.com", r"static\.ads-twitter\.com", r"tiktok\.com/i18n/pixel",
    r"intercom\.io", r"intercomcdn\.com", r"youtube\.com/embed", r"player\.vimeo\.com",
]
IMAGE_EXT = r"png|jpe?g|gif|webp|avif|svg|ico|bmp|tiff?"
FONT_EXT = r"woff2?|ttf|otf|eot"
MEDIA_EXT = r"mp4|webm|ogg|ogv|mp3|wav|m4a|m3u8|mpd|mov|avi|flac"


@dataclass
class ResourcePolicy:
    block_images: bool = True
    block_fonts: bool = True
    block_media: bool = True
    block_ads: bool = True
    extra: tuple[str, ...] = ()
    never: tuple[str, ...] = ()

    @classmethod
    def from_settings(cls, s) -> "ResourcePolicy":
        split = lambda v: tuple(x.strip() for x in (v or "").split(",") if x.strip())
        return cls(s.block_images, s.block_fonts, s.block_media, s.block_ads,
                   split(s.extra_block_patterns), split(s.never_block_patterns))

    def pattern(self) -> re.Pattern | None:
        alts: list[str] = []
        exts = [e for flag, e in ((self.block_images, IMAGE_EXT), (self.block_fonts, FONT_EXT),
                                  (self.block_media, MEDIA_EXT)) if flag]
        if exts:
            alts.append(r"\.(?:" + "|".join(exts) + r")(?:[?#]|$)")
        if self.block_ads:
            alts.append(r"^https?://(?:[^/]*\.)?(?:" + "|".join(AD_HOSTS) + r")")
        alts.extend(self.extra)
        if not alts:
            return None
        guard = r"^(?!.*(?:" + "|".join(NEVER_BLOCK + list(self.never)) + r"))"
        return re.compile(guard + r".*(?:" + "|".join(f"(?:{a})" for a in alts) + r")", re.I)

    def never_block(self, url: str) -> bool:
        return bool(re.search("|".join(NEVER_BLOCK + list(self.never)), url, re.I))

    async def install(self, ctx) -> None:
        pat = self.pattern()
        if pat is None:
            return

        async def handler(route):
            try:
                if self.never_block(route.request.url):
                    await route.fallback()
                else:
                    await route.abort("blockedbyclient")
            except Exception:  # page/context closing (or crashed) while the request was in flight
                pass
        await ctx.route(pat, handler)
