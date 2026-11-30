"""Document size labels for the event DESCRIPTION (standard library only).

A link may carry a size in bytes and a media type (MeetingRecord.link_info). When the build option
size_label_kinds names the link's kind and the link has a size, the label gets a bracketed suffix. A packet is a file
download, so its line is "Packet download (99 MB): https://..." (the label already says it is a file; the size
alone is bracketed). Without a size the line is exactly "<Label>: <url>".

Any other kind, if enabled in size_label_kinds, keeps the type-aware form "<Label> (<type>, <size>): <url>".
Media type mapping (deliberately small): application/pdf is "PDF"; any other or missing type is left out, giving
"<Label> (<size>)". The type alone never changes a line, and never appears for packets.

Size: decimal units (1 KB = 1000 bytes), rounded half up.
  under 1 MB          whole KB            0 -> "0 KB", 1..1499 -> "1 KB", 999400 -> "999 KB"
  1 MB to under 10 MB one decimal MB      1473145 -> "1.5 MB"
  10 MB to under 1 GB whole MB            98655037 -> "99 MB"
  1 GB and over       one decimal GB      "1.2 GB"
A value that rounds up into the next tier is shown in that tier (999600 bytes is "1.0 MB", not "1000 KB").
"""
MEDIA_TYPE_NAMES = {"application/pdf": "PDF"}


def _div_half_up(n, d):
    return (2 * n + d) // (2 * d)


def format_size(n):
    kb = _div_half_up(n, 1000)
    if n == 0:
        return "0 KB"
    if n < 1000 * 1000 and kb < 1000:
        return "%d KB" % max(kb, 1)
    tenths = _div_half_up(n, 100000)          # tenths of a MB
    if tenths < 100:
        return "%d.%d MB" % divmod(tenths, 10)
    mb = _div_half_up(n, 1000000)
    if mb < 1000:
        return "%d MB" % mb
    g = _div_half_up(n, 100000000)            # tenths of a GB
    return "%d.%d GB" % divmod(g, 10)


def label_suffix(info, kind=None):
    """" (99 MB)" for a packet, " (PDF, 99 MB)" for another kind, from one link_info entry; "" when it has no size."""
    if not info or info.get("size_bytes") is None:
        return ""
    parts = []
    name = MEDIA_TYPE_NAMES.get(info.get("media_type")) if kind != "packet" else None
    if name:
        parts.append(name)
    parts.append(format_size(info["size_bytes"]))
    return " (%s)" % ", ".join(parts)
