"""Glyph tiers for the tabs, pill, list and detail.

Two tiers: "nerd" (Nerd Font v3 Material Design icons) and "plain" (characters any
font has, for clients without a Nerd Font). Keys name a meaning, not a codepoint.
All glyphs are \\u / \\U escapes: never paste the raw character.
"""
import unicodedata

NERD = "nerd"
PLAIN = "plain"
TIERS = (NERD, PLAIN)
NARROW_COLS = 63  # a client narrower than this gets the plain tier

# meaning -> (nerd, plain). A blank plain entry means "no glyph, let the label carry it".
GLYPHS = {
  "branch": ("\uf126", ""),
  "worktree": ("\U000F0645", ""),
  "dir": ("\U000F024B", ""),
  "context": ("\U000F01BC", ""),
  "five_hour": ("\uf017", "5h"),
  "seven_day": ("\uf073", "7d"),
  "usd": ("\U000F01C1", "USD"),
  "model": ("\U000F0BC9", ""),
  "thinking": ("\U000F1344", ""),
  "jira": ("\U000F0516", ""),
  "pr": ("\U000F04C2", "PR"),
  "tool": ("\U000F1064", ""),
  "loop": ("\U000F04E7", "\u21bb"),
  "drift": ("\U000F0F8B", "\u219d"),
  "subagent": ("\U000F0849", "+"),
  "swd": ("\U000F0BC9", ""),
  "estimator": ("\U000F09D1", ""),
  "headless": ("\U000F018D", ""),
  "background": ("\U000F0247", "bg"),
  "question": ("\U000F1738", "!"),
  "error": ("\U000F0159", "\u2717"),
  "faces": ("\U000F0BC9", ""),
  "settings": ("\U000F0493", ""),
  "me": ("\uf0c3", ""),
  "timer": ("\U000F051B", ""),
  "tasks": ("\U000F0756", ""),
  "chevron": ("\U000F0140", ""),
  "next": ("\U000F0054", "\u2192"),
  "cache": ("\U000F140B", "cache"),
  "cold": ("\U000F0717", ""),
  "bell": ("\U000F009A", ""),
  "soft": ("\U000F0208", ""),
  "on": ("\U000F0521", "on"),
  "off": ("\U000F0A19", "off"),
  "up": ("\U000F0737", "\u2191"),
  "down": ("\U000F072E", "\u2193"),
  "mcp": ("\U000F06A5", "mcp"),
  "sum": ("\u03a3", "\u03a3"),
}

# state -> glyph per tier (ux.md S1; plain: > ! check cross = - + z). "delegating", an hourglass
# or a doubled "running", is a parent that rests while its subagents work. "quiet" is a run that
# has stalled, so a pause to the running play; the zzz is an idle agent with a cold cache
STATE_GLYPH = {
  NERD: {
    "running": "\U000F040A", "waiting": "\U000F0E47", "done": "\U000F012C",
    "quiet": "\U000F03E4", "error": "\U000F0159", "idle": "\U000F0766",
    "spawned": "\U000F0419", "delegating": "\U000F078C", "asleep": "\U000F04B2",
  },
  PLAIN: {
    "running": ">", "waiting": "!", "done": "\u2713", "quiet": "=",
    "error": "\u2717", "idle": "-", "spawned": "+", "delegating": "\u00bb", "asleep": "z",
  },
}

# state -> palette name. Waiting is warn: accent is the current tab. "spawned" is a new
# session nobody has prompted yet: drawn as its own state, counted as idle.
STATE_COLOUR = {
  "waiting": "warn", "error": "error", "done": "ok", "quiet": "muted",
  "running": "blue", "spawned": "purple", "idle": "fg_faint", "delegating": "info",
  "asleep": "indigo",
}

SPINNER = {
  NERD: ["\u280b", "\u2819", "\u2839", "\u2838", "\u283c", "\u2834", "\u2826", "\u2827", "\u2807", "\u280f"],
  PLAIN: ["|", "/", "-", "\\"],
}
SPINNER_MS = {NERD: 90, PLAIN: 120}

# progress bar cells: (on, off)
BAR = {NERD: ("\u25b0", "\u25b1"), PLAIN: ("\u2588", "\u2591")}
SPARK = "\u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"

# roadmap steps: skipped is decided against, followup a suggestion beyond the prompt
MILESTONE = {
  NERD: {"done": "\U000F012C", "current": "\U000F0AA1", "todo": "\U000F0766",
         "skipped": "\U000F0377", "followup": "\U000F0336"},
  PLAIN: {"done": "\u2713", "current": ">", "todo": "-", "skipped": "x", "followup": "*"},
}

# hard structure, the same on both tiers (all one cell)
STRUCT = {
  "rule": "\u2500", "vbar": "\u2502", "rail_done": "\u2503", "rail_todo": "\u2502",
  "tree_mid": "\u251c", "tree_last": "\u2514", "cut": "\u203a", "ellipsis": "\u2026",
  "select": "\u258c",
}

# nerd-tier faces, one per repo (ux.md I1): sets of (name, glyph), in the order they are dealt.
# faces.json holds the names, so a name never changes; no two faces share a name or a glyph
SETS = (
  ("arcade", (
    ("robot", "\U000F06A9"), ("invader", "\U000F0BC9"), ("alien", "\U000F089A"),
    ("ghost", "\U000F02A0"), ("pacman", "\U000F0BAF"), ("ufo", "\U000F10C4"),
    ("jellyfish", "\U000F0F01"), ("owl", "\U000F03D2"), ("controller", "\U000F0B82"),
    ("sword", "\U000F04E5"), ("crown", "\U000F01A5"), ("skull", "\U000F068C"),
  )),
  ("critters", (
    ("cat", "\U000F011B"), ("dog", "\U000F0A43"), ("rabbit", "\U000F0907"),
    ("turtle", "\U000F0CD7"), ("fish", "\U000F023A"), ("bird", "\U000F15C6"),
    ("penguin", "\U000F0EC0"), ("duck", "\U000F01E5"), ("panda", "\U000F03DA"),
    ("koala", "\U000F173F"), ("bee", "\U000F0FA1"), ("ladybug", "\U000F082D"),
    ("spider", "\U000F11EA"), ("elephant", "\U000F07C6"),
  )),
  ("harvest", (
    ("apple", "\U000F025B"), ("cherries", "\U000F1042"), ("citrus", "\U000F1043"),
    ("grapes", "\U000F1044"), ("pineapple", "\U000F1046"), ("watermelon", "\U000F1047"),
    ("pear", "\U000F1A0E"), ("carrot", "\U000F010F"), ("mushroom", "\U000F07DF"),
    ("chili", "\U000F07B4"), ("corn", "\U000F07B8"), ("sprout", "\U000F0E66"),
    ("leaf", "\U000F032A"), ("cactus", "\U000F0DB5"),
  )),
  ("cosmos", (
    ("rocket", "\U000F14DE"), ("moon", "\U000F0F65"), ("sun", "\U000F05A8"),
    ("earth", "\U000F01E7"), ("meteor", "\U000F0629"), ("telescope", "\U000F0B4E"),
    ("satellite", "\U000F0471"), ("comet", "\U000F1741"), ("orbit", "\U000F0018"),
    ("atom", "\U000F0768"), ("saucer", "\U000F10C5"), ("station", "\U000F1383"),
  )),
  ("shapes", (
    ("circle", "\U000F012F"), ("square", "\U000F0764"), ("triangle", "\U000F0536"),
    ("rhombus", "\U000F070B"), ("hexagon", "\U000F02D8"), ("pentagon", "\U000F0701"),
    ("octagon", "\U000F03C3"), ("star", "\U000F04CE"), ("heart", "\U000F02D1"),
    ("club", "\U000F08CE"), ("spade", "\U000F08D1"), ("shield", "\U000F0498"),
  )),
)
SPECIES = tuple(face for _, faces in SETS for face in faces)
ORIGINAL = tuple(name for name, _ in SPECIES[:8])  # the only faces there were before the sets

# plain-tier faces: Greek letters no Latin letter imitates, and the letter a repo name
# sounds like (first matching character of the name)
GREEK = ("\u03b4", "\u03b6", "\u03bb", "\u03be", "\u03c0", "\u0398", "\u03a0", "\u03a6", "\u03a8", "\u03a9")
GREEK_SOUNDS = {
  "d": "\u03b4", "z": "\u03b6", "l": "\u03bb", "x": "\u03be", "p": "\u03c0",
  "t": "\u0398", "f": "\u03a6", "o": "\u03a9",
}


def _tier(tier):
  if tier not in TIERS:
    raise ValueError("unknown tier %r" % (tier,))
  return tier


def tier_for_width(client_width):
  """Tier for a client width: an int or tmux's text; anything unreadable is nerd."""
  try:
    return PLAIN if int(client_width) < NARROW_COLS else NERD
  except (TypeError, ValueError, OverflowError):
    return NERD


def glyph(key, tier):
  return GLYPHS[key][0 if _tier(tier) == NERD else 1]


def glyph_sp(key, tier):
  """Glyph plus one space, or nothing when the tier has no glyph for it."""
  g = glyph(key, tier)
  return g + " " if g else ""


def tag(key, value, tier):
  """Glyph then value. Nerd glyphs overrun their cell, so they get a space; plain ones
  only when they end in a letter or digit ("USD 3.12", "mcp 1"), not a symbol."""
  g = glyph(key, tier)
  spaced = bool(g) and (tier == NERD or g[-1].isalnum())
  return g + (" " if spaced else "") + str(value)


def state_glyph(state, tier):
  table = STATE_GLYPH[_tier(tier)]
  return table.get(state, table["idle"])


def spinner_frame(tier, t_ms):
  frames = SPINNER[_tier(tier)]
  return frames[int(t_ms // SPINNER_MS[tier]) % len(frames)]


def cell_width(s):
  """Terminal cells: East Asian W/F is 2, combining and format marks 0, everything else 1.

  Private Use Area and Greek are East Asian Ambiguous and count as 1 (probe p7b).
  """
  if s.isascii():  # no ASCII char is wide or a mark
    return len(s)
  n = 0
  for ch in s:
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
      continue
    n += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
  return n
