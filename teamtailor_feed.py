"""Bounded parser for the public Teamtailor RSS format."""
import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

MAX_RAW = 8_000_000


def teamtailor_url(url):
    if not isinstance(url, str) or len(url)>1800 or any(ord(c)<33 for c in url):
        raise ValueError("invalid Teamtailor URL")
    p = urlsplit(url)
    if (p.scheme != "https" or p.username or p.password or p.port not in (None,443)
            or p.fragment or not re.fullmatch(r"[a-z0-9-]+\.teamtailor\.com",p.hostname or "")):
        raise ValueError("invalid Teamtailor host or route")
    if re.search(r"(?:^|[&;])(?:token|access_token|auth|password|signature|session|api_key|code)=",p.query,re.I):
        raise ValueError("possible credential-bearing URL")
    return p


def teamtailor_rss(raw, url):
    """Read public Teamtailor RSS listing observations, never a live application verdict."""
    p=teamtailor_url(url)
    if not re.fullmatch(r"[a-z0-9-]+\.teamtailor\.com",p.hostname or "") or p.path!="/jobs.rss":
        raise ValueError("unsupported Teamtailor RSS endpoint")
    if len(raw)>MAX_RAW or b"\x00" in raw:
        raise ValueError("unsupported RSS size or encoding")
    # Decode before parsing and reject DTD/entity declarations (including internal entities).
    text=raw.decode("utf-8-sig")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b",text,re.I):
        raise ValueError("DTD/entity declarations not allowed")
    root=ET.fromstring(text)
    channel=root.find("channel")
    if root.tag!="rss" or channel is None:
        raise ValueError("invalid RSS channel")
    ns={"l":"https://teamtailor.com/locations"}
    rows=[]
    seen={}
    for item in channel.findall("item"):
        guid=(item.findtext("guid") or "").strip().lower()
        title=(item.findtext("title") or "").strip()
        link=(item.findtext("link") or "").strip()
        route=teamtailor_url(link)
        if (not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",guid)
                or not title or route.hostname!=p.hostname
                or not re.fullmatch(r"/jobs/[0-9]+(?:-[^/]+)?/?",route.path)):
            raise ValueError("invalid RSS role identity")
        if guid in seen:
            raise ValueError("duplicate RSS GUID within page")
        seen[guid]=link
        posted=(item.findtext("pubDate") or "").strip()
        date=parsedate_to_datetime(posted) if posted else None
        if date and date.tzinfo is None:
            raise ValueError("RSS publication date lacks timezone")
        locations=[]
        for loc in item.findall("l:locations/l:location",ns):
            country=(loc.findtext("l:country",namespaces=ns) or "").strip()
            city=(loc.findtext("l:city",namespaces=ns) or "").strip()
            market={"singapore":"SG","malaysia":"MY","china":"CN"}.get(country.casefold())
            locations.append({"country":country,"city":city,"market":market})
        rows.append({"id":guid,"title":title,"url":link,
                     "description":item.findtext("description") or "",
                     "published_at":date.isoformat() if date else "",
                     "locations":locations,"remote_status":item.findtext("remoteStatus") or ""})
    return rows


