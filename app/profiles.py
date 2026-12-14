"""Search profiles: what to search for, which feed it lands in, and how to recognize matches.

Every `searches` entry costs one ShopGoodwill request per run, so the list is deliberately tight.
`match` patterns are regexes run against titles (case-insensitive). They also classify items found by
other searches (especially the San Diego pickup scan, which pulls every local listing regardless of keyword).

`cadence`: every_scan (4x/day) | twice_daily | daily
Editable from Settings > Search profiles; the dashboard stores an override copy in the DB.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from . import db, settings

DEFAULT_PROFILES: list[dict[str, Any]] = [
    # ------------------------------------------------------------- Priority 1/2: San Diego pickup
    {
        "id": "sd-local-all", "name": "San Diego pickup-only (everything)", "feed": "resale", "priority": 1,
        "group": "local", "kind": "local_scan", "searches": [], "cadence": "every_scan",
        "match": [], "exclude": [], "notes": "Pulls every San Diego pickup-only listing; each one is evaluated.",
    },
    {
        "id": "local-bulk", "name": "Local bulk lots & collections", "feed": "resale", "priority": 1, "group": "local",
        "kind": "classifier", "searches": [], "local_only": True,
        "match": [r"\blot\b", r"\bbulk\b", r"collection", r"\bestate\b", r"assorted", r"\bbox(es)? of\b", r"\bcrate",
                  r"pallet", r"misc", r"mixed", r"\bbundle\b", r"\bgaylord\b"],
    },
    {
        "id": "local-large", "name": "Large / hard-to-ship local items", "feed": "resale", "priority": 2, "group": "local",
        "kind": "classifier", "searches": [], "local_only": True,
        "match": [r"speaker", r"receiver", r"stereo", r"amplifier", r"\bamp\b", r"furniture", r"desk", r"chair",
                  r"cabinet", r"server", r"rack", r"printer", r"bicycle", r"\bbike\b", r"guitar", r"piano", r"keyboard",
                  r"drum", r"\btv\b", r"monitor", r"tool", r"compressor", r"generator", r"commercial", r"espresso",
                  r"turntable", r"record", r"vinyl", r"herman miller", r"steelcase", r"aeron", r"humanscale"],
    },
    # ------------------------------------------------------------- Priority 3: records
    {
        "id": "vinyl-bulk", "name": "Record collections & bulk vinyl", "feed": "both", "priority": 3, "group": "vinyl",
        "searches": ["vinyl record lot", "record collection", "lp lot", "vinyl lot", "45 rpm lot", "12 inch singles"],
        "cadence": "every_scan",
        "match": [r"(vinyl|record|lp|albums?|45s?|12\"|12 inch).{0,40}(lot|collection|bulk|crate|box)",
                  r"(lot|collection|box|crate) of .{0,20}(records|vinyl|lps|albums)"],
        "exclude": [r"record player only", r"cd lot", r"cassette player"],
    },
    {
        "id": "vinyl-rare", "name": "Promo / white label / test pressings", "feed": "both", "priority": 3, "group": "vinyl",
        "searches": ["promo vinyl", "test pressing", "white label", "dj promo", "hip hop vinyl", "rap vinyl", "soul lp",
                     "funk lp", "jazz lp"],
        "cadence": "twice_daily",
        "match": [r"promo", r"test press", r"white label", r"\bdj\b.{0,20}(copy|promo|vinyl)", r"hip.?hop", r"\brap\b",
                  r"\bsoul\b", r"\bfunk\b", r"\bjazz\b", r"\br&b\b", r"blue note", r"motown", r"stax",
                  r"original press", r"1st press", r"first press"],
        "exclude": [r"\bcd\b", r"cassette player", r"poster only"],
        "requires_any": [r"vinyl", r"\blp\b", r"record", r"12\"", r"12 inch", r"45"],
    },
    # ------------------------------------------------------------- Priority 6 (personal): Wu-Tang & Mac Miller
    {
        "id": "wu-tang", "name": "Wu-Tang Clan (anything)", "feed": "personal", "priority": 1, "group": "wu-tang",
        "alert_always": True, "cadence": "every_scan",
        "searches": ["wu tang", "wutang", "wu wear", "raekwon", "ghostface", "method man", "dirty bastard", "gza",
                     "rza", "inspectah deck", "cappadonna", "masta killa", "u-god", "redman", "gravediggaz",
                     "killarmy", "cuban linx"],
        "match": [r"wu[\s\-]?tang", r"wu[\s\-]?wear", r"\brza\b", r"\bgza\b", r"method man", r"ghost\s?face",
                  r"raekwon", r"ol'? dirty", r"\bodb\b", r"inspectah", r"u-?god", r"masta killa", r"cappadonna",
                  r"\bredman\b", r"gravediggaz", r"killarmy", r"cuban linx", r"36 chambers", r"liquid swords",
                  r"ironman", r"tical"],
        "exclude": [r"redman (chewing|tobacco|pouch)", r"red man (chewing|tobacco)", r"\bscream\b", r"halloween",
                    r"costume", r"\bmask", r"tumbler", r"(matt|dave) redman", r"worship", r"hymn", r"christian",
                    r"gospel", r"\bcup\b"],
        "deprioritize": [r"\bt-?shirt\b(?!.*(vintage|90s|rare|single stitch|promo|tour))"],
    },
    {
        "id": "purple-tape", "name": "Raekwon Purple Tape (original cassette)", "feed": "personal", "priority": 1,
        "group": "wu-tang", "alert_always": True, "kind": "classifier", "searches": [],
        "match": [r"cuban linx.{0,60}(cassette|tape|purple)", r"purple tape", r"(cassette|tape).{0,60}cuban linx"],
    },
    {
        "id": "mac-miller", "name": "Mac Miller (anything)", "feed": "personal", "priority": 1, "group": "mac-miller",
        "alert_always": True, "cadence": "every_scan",
        "searches": ["mac miller", "divine feminine"],
        "match": [r"mac miller", r"divine feminine", r"blue slide park", r"watching movies with the sound off",
                  r"go:od am", r"good am", r"swimming.{0,20}(vinyl|lp)", r"circles.{0,20}(mac|vinyl|lp)",
                  r"faces.{0,20}(mac|vinyl)", r"k\.?i\.?d\.?s"],
        "requires_any_if": {r"good am|swimming|circles|faces|kids": [r"mac", r"miller"]},
        "notes": "Watch for the Urban Outfitters alternate grandmother-photo Divine Feminine relisting. Do not confuse with pink vinyl represses.",
    },
    {
        "id": "divine-feminine-uo", "name": "Divine Feminine UO alternate cover", "feed": "personal", "priority": 1,
        "group": "mac-miller", "alert_always": True, "kind": "classifier", "searches": [],
        "match": [r"divine feminine.{0,80}(urban outfitters|\buo\b|alternate|alt\.? cover|grandm)",
                  r"(urban outfitters|\buo\b|alternate|grandm).{0,80}divine feminine"],
    },
    # ------------------------------------------------------------- Personal wishlist
    {
        "id": "dj-mixer", "name": "DJ mixers with phono + effects", "feed": "both", "priority": 4, "group": "dj",
        "cadence": "twice_daily",
        "searches": ["dj mixer", "pioneer djm", "rane mixer", "allen heath xone", "numark mixer", "denon dj mixer"],
        "match": [r"djm[\s\-]?\d", r"rane\s?(seventy|72|62|70|sixty|ttm|mp)", r"xone", r"numark.{0,20}mixer",
                  r"denon.{0,20}(x1|x1800|x1850|mixer)", r"dj mixer", r"pioneer.{0,10}mixer"],
        "exclude": [r"cake mixer", r"kitchen", r"stand mixer", r"kitchenaid", r"hand mixer", r"paint mixer"],
        "notes": "Must have dedicated phono inputs; prefer built-in effects (DJM-750/850/900, Rane 72, Xone:92 has filters, Denon X1850).",
    },
    {
        "id": "turntable-dd", "name": "Direct-drive DJ turntables", "feed": "both", "priority": 4, "group": "dj",
        "cadence": "twice_daily",
        "searches": ["technics 1200", "technics 1210", "audio technica lp120", "at-lp1240", "pioneer plx",
                     "reloop turntable", "direct drive turntable", "stanton turntable", "vestax turntable"],
        "match": [r"sl[\s\-]?12[01]0", r"technics.{0,20}1[12]\d0", r"lp[\s\-]?120", r"lp[\s\-]?1240", r"plx[\s\-]?\d",
                  r"reloop.{0,20}(rp|turntable)", r"direct[\s\-]drive", r"stanton.{0,20}(st|str|t\.?\d)",
                  r"vestax.{0,20}pdx"],
        "personal_exclude": [r"belt[\s\-]drive", r"crosley", r"victrola", r"suitcase"],
    },
    {
        "id": "dj-cartridge", "name": "Scratch-rated cartridges & styli", "feed": "personal", "priority": 4,
        "group": "dj", "cadence": "daily",
        "searches": ["ortofon", "concorde", "shure m44", "dj needle"],
        "match": [r"concorde", r"ortofon.{0,30}(scratch|vnl|om|dj|pro s|nightclub|q\.?bert)", r"m44[\s\-]?7",
                  r"shure.{0,10}m44", r"scratch.{0,20}(cartridge|needle|stylus)"],
        "personal_exclude": [r"elliptical", r"shibata", r"2m (red|blue|bronze|black)", r"micro.?line"],
    },
    {
        "id": "gpu-16gb", "name": "NVIDIA GPUs 16GB+ VRAM", "feed": "both", "priority": 4, "group": "ai-hardware",
        "cadence": "every_scan",
        "searches": ["rtx 3090", "rtx 4090", "rtx 5090", "rtx 4080", "rtx 5080", "rtx a6000", "rtx a5000",
                     "nvidia tesla", "rtx 4070 ti super", "rtx 4060 ti"],
        "match": [r"rtx\s?(3090|4090|5090|4080|5080|5070\s?ti|4070\s?ti\s?super|4060\s?ti)", r"rtx\s?a\d{4}",
                  r"\ba[456]000\b", r"tesla\s?(p40|p100|v100|t4|a\d+)", r"quadro\s?(rtx\s?)?(5000|6000|8000)",
                  r"\bl4\b", r"\ba100\b", r"\bh100\b"],
        "exclude": [r"box only", r"empty box", r"for parts.*no gpu"],
    },
    {
        "id": "ai-boards", "name": "AI / dev boards (Jetson, Pi, Arduino, ESP32, TPUs)", "feed": "both",
        "priority": 5, "group": "ai-hardware", "cadence": "twice_daily",
        "searches": ["jetson", "raspberry pi 5", "raspberry pi 4", "arduino", "esp32", "coral tpu", "hailo",
                     "robotics kit"],
        "match": [r"jetson", r"raspberry pi\s?(5|4)", r"\bpi\s?5\b", r"arduino", r"esp32", r"coral", r"hailo",
                  r"\btpu\b", r"robotics kit", r"orin", r"xavier", r"single board computer"],
        "exclude": [r"pi pie", r"raspberry (jam|jelly|bush|plant)"],
    },
    {
        "id": "minipc-homelab", "name": "Mini PCs, DDR5, home lab", "feed": "both", "priority": 5,
        "group": "ai-hardware", "cadence": "twice_daily",
        "searches": ["mini pc", "intel nuc", "minisforum", "beelink", "ddr5", "mini itx motherboard",
                     "micro atx motherboard", "synology", "qnap", "unifi", "mikrotik", "enterprise ssd"],
        "match": [r"mini\s?pc", r"\bnuc\b", r"minisforum", r"beelink", r"ddr5", r"mini[\s\-]?itx", r"micro[\s\-]?atx",
                  r"synology", r"qnap", r"unifi", r"ubiquiti", r"mikrotik", r"u\.2", r"enterprise (ssd|nvme)",
                  r"\bnas\b"],
    },
    {
        "id": "camera", "name": "Pro digital cameras (Sony a7-class)", "feed": "both", "priority": 4, "group": "cameras",
        "cadence": "twice_daily",
        "searches": ["sony a7", "sony alpha", "sony a6000", "canon eos r", "nikon z", "fujifilm x-t", "lumix g",
                     "mirrorless camera"],
        "match": [r"\ba7\s?(r|s|c)?\s?(ii|iii|iv|2|3|4)?\b", r"ilce[\s\-]?\d", r"alpha\s?a?\d", r"a6[0-7]\d0",
                  r"eos\s?r\d?", r"nikon\s?z\s?\d", r"x-?t\d", r"x-?s\d\d", r"lumix\s?(g|s)", r"mirrorless"],
        "personal_exclude": [r"lens only", r"^(?!.*(camera|body)).*\blens\b"],
        "notes": "Body first; standalone lenses count as resale only.",
    },
    {
        "id": "sneakers", "name": "Jordans / Air Max 1 size 10, Wallabees", "feed": "personal", "priority": 5,
        "group": "sneakers", "cadence": "twice_daily",
        "searches": ["air jordan", "jordan retro", "air max 1", "clarks wallabee", "wallabees"],
        "match": [r"jordan", r"air max 1\b", r"wallabee"],
        "requires_any": [r"(size|sz|us|men'?s)\s?10\b", r"\b10\s?(m|us|men)", r"wallabee"],
    },
    {
        "id": "sunglasses", "name": "Persol & Tom Ford sunglasses", "feed": "personal", "priority": 5,
        "group": "sunglasses", "cadence": "daily",
        "searches": ["persol", "tom ford sunglasses"],
        "match": [r"persol", r"tom ford.{0,30}(sunglass|glasses|eyewear|frames)"],
    },
    {
        "id": "golf-lh", "name": "Left-handed golf clubs", "feed": "personal", "priority": 6, "group": "golf",
        "cadence": "daily",
        "searches": ["left handed golf", "left hand golf clubs", "lh golf"],
        "match": [r"left[\s\-]?hand", r"\blh\b.{0,20}(golf|iron|driver|putter|club)", r"lefty"],
        "requires_any": [r"golf", r"iron", r"driver", r"putter", r"wedge", r"club"],
    },
    {
        "id": "beach-cruiser", "name": "Beach cruisers (San Diego pickup)", "feed": "personal", "priority": 5,
        "group": "bikes", "kind": "classifier", "local_only": True, "searches": [],
        "match": [r"cruiser", r"schwinn", r"electra", r"firmstrong", r"sixthreezero", r"huffy.{0,20}cruiser",
                  r"bicycle", r"\bbike\b"],
        "exclude": [r"exercise bike", r"stationary", r"peloton", r"bike rack", r"bike pump", r"kids?'? bike"],
    },
    {
        "id": "music-electronics", "name": "Music electronics (synths, samplers, pedals, keys)", "feed": "both",
        "priority": 4, "group": "music-gear", "cadence": "twice_daily",
        "searches": ["synthesizer", "drum machine", "sampler", "midi controller", "guitar pedal", "effects pedal",
                     "audio interface", "keyboard workstation", "groovebox"],
        "match": [r"synth", r"drum machine", r"sampler", r"\bmpc\b", r"sp[\s\-]?404", r"midi (controller|keyboard)",
                  r"(guitar|effects?|fuzz|delay|reverb|distortion|overdrive|looper) pedal", r"boss\s?(rc|ds|dd|rv|ge|me|gt)",
                  r"\b(korg|roland|moog|novation|arturia|elektron|akai|nord|yamaha (dx|motif|mx|montage)|teenage engineering|op-1|"
                  r"behringer|strymon|electro[\s\-]?harmonix|line 6|kemper|eventide|native instruments)\b", r"audio interface",
                  r"groovebox", r"workstation keyboard", r"keyboard workstation", r"theremin"],
        "exclude": [r"computer keyboard", r"typewriter", r"keyboard cover", r"kids?'? keyboard", r"toy", r"\bcasio sa-"],
    },
    # ------------------------------------------------------------- broad sweep: anything valuable ending soon
    {
        "id": "broad-ending", "name": "Everything ending soon (broad sweep)", "feed": "resale", "priority": 5,
        "group": "broad", "kind": "sweep", "searches": [], "cadence": "every_scan",
        "notes": "Pages through ALL auctions sorted by soonest ending; only items that look valuable are kept.",
    },
    {
        "id": "broad-value", "name": "Looks valuable (brand / model keywords)", "feed": "resale", "priority": 5,
        "group": "broad", "kind": "classifier", "searches": [],
        "match": [r"\b(apple|macbook|ipad|iphone|airpods|sony|bose|sonos|nintendo|switch oled|playstation|ps5|xbox series|"
                  r"dyson|kitchenaid|vitamix|le creuset|all-?clad|yeti|herman miller|steelcase|lego|pokemon|"
                  r"rolex|omega|seiko|tag heuer|cartier|tiffany|louis vuitton|gucci|chanel|coach|hermes|prada|"
                  r"canon|nikon|fujifilm|leica|hasselblad|gopro|dji|garmin|bang & olufsen|b&o|marantz|mcintosh|"
                  r"technics|pioneer|denon|onkyo|klipsch|jbl|fender|gibson|martin|taylor|roland|korg|moog|"
                  r"snap[\s\-]?on|festool|milwaukee|dewalt|makita|fluke|rtx|geforce|radeon|ryzen|threadripper|"
                  r"intel core i[79]|ddr5|nvme|synology|ubiquiti|cisco|sterling silver|\b14k\b|\b18k\b|gold coin|"
                  r"silver coin|morgan dollar|first edition|signed|autograph)\b"],
        "exclude": [r"\bcase only\b", r"\bbox only\b", r"empty box", r"replica", r"inspired", r"costume jewelry",
                    r"for parts only.*cracked", r"manual only", r"charger only", r"cable only"],
    },
    # ------------------------------------------------------------- Priority 5: targeted resale categories
    {"id": "tools-pro", "name": "Professional tools", "feed": "resale", "priority": 5, "group": "tools",
     "cadence": "every_scan", "searches": ["snap-on", "matco", "festool", "milwaukee m18", "tool lot"],
     "match": [r"snap[\s\-]?on", r"matco", r"festool", r"milwaukee", r"mac tools", r"knipex", r"wera", r"tool lot"]},
    {"id": "test-equip", "name": "Diagnostic & test equipment", "feed": "resale", "priority": 5, "group": "test",
     "cadence": "twice_daily", "searches": ["fluke", "flir", "oscilloscope", "tektronix"],
     "match": [r"fluke", r"\bflir\b", r"oscilloscope", r"tektronix", r"keysight", r"agilent", r"rigol",
               r"klein.{0,20}tester", r"network tester"]},
    {"id": "pro-audio", "name": "Pro audio", "feed": "resale", "priority": 5, "group": "audio",
     "cadence": "twice_daily", "searches": ["shure sm7b", "universal audio", "focusrite", "studio monitors", "zoom h6"],
     "match": [r"sm7b", r"universal audio", r"\bapollo\b", r"focusrite", r"scarlett", r"studio monitor", r"zoom h\d",
               r"tascam dr", r"yamaha hs\d", r"krk", r"neumann", r"genelec"]},
    {"id": "production", "name": "Music production hardware", "feed": "resale", "priority": 5, "group": "audio",
     "cadence": "every_scan",
     "searches": ["akai mpc", "sp-404", "maschine", "synthesizer", "drum machine", "roland tr"],
     "match": [r"\bmpc\b", r"sp[\s\-]?404", r"maschine", r"synthesizer", r"\bsynth\b", r"drum machine", r"tr[\s\-]?\d0\d",
               r"moog", r"korg (minilogue|ms|volca|triton)", r"novation", r"elektron", r"sequential", r"juno"]},
    {"id": "vintage-audio", "name": "Vintage audio", "feed": "resale", "priority": 5, "group": "audio",
     "cadence": "every_scan", "searches": ["marantz", "sansui", "mcintosh", "vintage receiver", "pioneer sx"],
     "match": [r"marantz", r"sansui", r"mcintosh", r"pioneer sx", r"technics sa", r"vintage (receiver|amplifier|stereo)",
               r"klipsch (heresy|cornwall|la scala|forte)", r"jbl l\d\d"]},
    {"id": "enterprise-it", "name": "Enterprise IT & servers", "feed": "resale", "priority": 5, "group": "it",
     "cadence": "twice_daily", "searches": ["poweredge", "supermicro", "ecc ddr5", "server lot"],
     "match": [r"poweredge", r"supermicro", r"proliant", r"ecc", r"xeon", r"epyc", r"\bserver\b", r"10gbe", r"sfp\+"]},
    {"id": "retro-gaming", "name": "Retro gaming", "feed": "resale", "priority": 5, "group": "gaming",
     "cadence": "every_scan",
     "searches": ["game boy", "nintendo ds", "gamecube", "sega", "video game lot"],
     "match": [r"game\s?boy", r"nintendo ds", r"\b3ds\b", r"gamecube", r"\bsega\b", r"dreamcast", r"genesis", r"n64",
               r"nintendo 64", r"\bsnes\b", r"\bnes\b", r"video game lot", r"games? lot", r"psp", r"ps1"]},
    {"id": "instruments", "name": "Quality guitars & instruments", "feed": "resale", "priority": 5,
     "group": "instruments", "cadence": "twice_daily",
     "searches": ["fender", "gibson", "taylor guitar", "martin guitar"],
     "match": [r"fender", r"gibson", r"taylor", r"martin", r"epiphone", r"gretsch", r"rickenbacker", r"\bprs\b"]},
    {"id": "photo-gear", "name": "Lenses & camera bundles", "feed": "resale", "priority": 5, "group": "cameras",
     "cadence": "daily", "searches": ["camera lens lot", "sony fe lens", "canon l lens"],
     "match": [r"\bfe\b.{0,20}(lens|f/?\d)", r"\bl\b.{0,5}lens", r"sigma art", r"lens lot", r"camera lot"]},
    {"id": "3d-print", "name": "3D printers", "feed": "resale", "priority": 5, "group": "3d",
     "cadence": "daily", "searches": ["bambu lab", "prusa"],
     "match": [r"bambu", r"prusa", r"\bx1c?\b", r"\bp1[ps]\b", r"\ba1 mini\b"]},
    {"id": "office-premium", "name": "Premium office furniture (local)", "feed": "resale", "priority": 2,
     "group": "office", "kind": "classifier", "local_only": True, "searches": [],
     "match": [r"herman miller", r"aeron", r"embody", r"steelcase", r"leap", r"gesture", r"humanscale", r"knoll"]},
    {"id": "bulk-nationwide", "name": "Shippable bulk lots with resale value", "feed": "resale", "priority": 4,
     "group": "bulk", "cadence": "every_scan",
     "searches": ["electronics lot", "camera lot", "audio lot", "computer parts lot"],
     "match": [r"(electronics|camera|audio|computer|tech|gaming|stereo).{0,25}lot", r"lot of .{0,30}(cameras|consoles|phones|laptops)"]},
]


CADENCES = ("none", "daily", "twice_daily", "every_scan")


def saved_searches() -> list[dict[str, Any]]:
    """Searches typed into the app's store-wide search box. cadence 'none' = searched once, not repeated."""
    v = settings.get("x_saved_searches")
    return v if isinstance(v, list) else []


def _saved_profile(s: dict[str, Any]) -> dict[str, Any]:
    return {"id": s["id"], "name": s["text"], "feed": "both", "priority": 4, "group": "saved", "kind": "saved",
            "searches": [s["text"]], "cadence": s.get("cadence", "none"), "enabled": True, "match": [], "exclude": [],
            "notes": "Your saved search"}


def profiles() -> list[dict[str, Any]]:
    override = settings.get("x_profiles")
    base = override if isinstance(override, list) and override else DEFAULT_PROFILES
    return list(base) + [_saved_profile(s) for s in saved_searches()]


def by_id(pid: str) -> dict[str, Any] | None:
    return next((p for p in profiles() if p["id"] == pid), None)


@lru_cache(maxsize=4096)
def _rx(pattern: str) -> re.Pattern:
    return re.compile(pattern, re.I)


def _any(patterns: list[str] | None, text: str) -> str | None:
    for p in patterns or []:
        m = _rx(p).search(text)
        if m:
            return m.group(0)
    return None


def classify(title: str, is_local: bool, found_by: str | None = None) -> list[dict[str, Any]]:
    """Return a match record for each profile this title belongs to."""
    out = []
    t = title or ""
    for p in profiles():
        if p.get("local_only") and not is_local:
            continue
        if p.get("kind") == "sweep":
            continue
        if p.get("kind") == "local_scan":
            if is_local:
                out.append({"profile_id": p["id"], "feed": "resale", "priority": p["priority"],
                            "group": p["group"], "matched": "san diego pickup"})
            continue
        hit = _any(p.get("match"), t)
        if not hit and found_by == p["id"] and not p.get("match"):
            hit = "search"
        if not hit:
            continue
        if _any(p.get("exclude"), t):
            continue
        if p.get("requires_any") and not _any(p["requires_any"], t):
            continue
        cond = p.get("requires_any_if") or {}
        bad = False
        for trig, needs in cond.items():
            if _rx(trig).search(t) and not _any(needs, t):
                bad = True
        if bad:
            continue
        feeds = ["resale", "personal"] if p["feed"] == "both" else [p["feed"]]
        for feed in feeds:
            if feed == "personal" and _any(p.get("personal_exclude"), t):
                continue
            prio = p["priority"]
            if feed == "personal" and _any(p.get("deprioritize"), t):
                prio += 2
            out.append({"profile_id": p["id"], "feed": feed, "priority": prio, "group": p["group"],
                        "matched": hit, "alert_always": bool(p.get("alert_always"))})
    return out


def search_plan(kind: str) -> list[dict[str, Any]]:
    """kind: every_scan | twice_daily | daily -> list of (profile, search text)."""
    order = {"every_scan": 0, "twice_daily": 1, "daily": 2}
    level = order.get(kind, 0)
    plan = []
    for p in profiles():
        if p.get("kind") in ("classifier", "local_scan", "sweep") or not p.get("enabled", True):
            continue
        if p.get("cadence") == "none":
            continue
        cad = order.get(p.get("cadence", "every_scan"), 0)
        if cad <= level:
            for s in p.get("searches", []):
                plan.append({"profile_id": p["id"], "search": s, "priority": p["priority"]})
    plan.sort(key=lambda x: x["priority"])
    return plan


def groups() -> list[str]:
    seen = []
    for p in profiles():
        g = p.get("group")
        if g and g not in seen:
            seen.append(g)
    return seen


# ---- GPU VRAM facts used to verify ">=16GB" instead of assuming ----
GPU_VRAM_GB = {
    "rtx 3090 ti": 24, "rtx 3090": 24, "rtx 4090": 24, "rtx 5090": 32, "rtx 4080 super": 16, "rtx 4080": 16,
    "rtx 5080": 16, "rtx 5070 ti": 16, "rtx 4070 ti super": 16, "rtx 4060 ti 16gb": 16, "rtx 4060 ti": 8,
    "rtx a6000": 48, "rtx a5000": 24, "rtx a4500": 20, "rtx a4000": 16, "a6000": 48, "a5000": 24, "a4000": 16,
    "tesla p40": 24, "tesla p100": 16, "tesla v100": 16, "tesla t4": 16, "a100": 40, "l4": 24,
    "quadro rtx 8000": 48, "quadro rtx 6000": 24, "quadro rtx 5000": 16,
}


def gpu_vram(title: str) -> tuple[int | None, str | None]:
    t = re.sub(r"\s+", " ", title.lower())
    m = re.search(r"(\d{1,2})\s?gb", t)
    stated = int(m.group(1)) if m else None
    for name in sorted(GPU_VRAM_GB, key=len, reverse=True):
        if name.replace("rtx ", "rtx ?") and re.search(name.replace(" ", r"\s?"), t):
            known = GPU_VRAM_GB[name]
            if name == "rtx 4060 ti" and stated == 16:
                known = 16
            return known, name
    return stated, None
