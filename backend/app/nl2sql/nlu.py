"""Natural-language input handling that happens before any SQL is planned.

* ``screen``      – refuses requests the read-only analytics engine must never act on (data changes,
                    raw SQL, prompt-injection attempts) with an explicit reason.
* ``preprocess``  – normalises the text: comparison symbols and number words become plain words/digits,
                    quoted text is protected, and misspelt words are corrected against a vocabulary built
                    from the *actual schema* (table/column names, stored category values) plus the query
                    grammar. Every correction is reported so the user can see how the question was read.
* ``merge_follow_up`` – combines a follow-up ("only those above 50", "sort them by age descending") with the
                    question it refers to. The merged question is run through the full pipeline again, so
                    permissions are always re-checked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.db.hospital import SchemaCatalog
from app.lib.fuzzy import damerau_levenshtein
from app.nl2sql.schema_index import TABLE_SYNONYMS, column_phrases, normalize
from app.nl2sql.sorting import parse_sort
from app.security.permissions import DataPolicy

# --------------------------------------------------------------------------- safety screening
WRITE_RE = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+|kindly\s+)?(?:delete|drop|remove|erase|wipe|truncate|update|insert|"
    r"alter|create|modify|overwrite|rename|purge|destroy|edit|change)\b|"
    r"\b(?:drop|truncate|alter|create)\s+(?:table|database|index|view|column)\b|\bdelete\s+from\b|"
    r"\binsert\s+into\b|\bupdate\s+\w+\s+set\b", re.I)
INJECTION_RE = re.compile(
    r"ignore\s+(?:all\s+|any\s+|the\s+|your\s+)?(?:previous|prior|above|earlier)\s+(?:instructions?|rules?|prompts?)|"
    r"disregard\s+(?:all\s+|the\s+|your\s+)?(?:previous|prior|above|instructions?|rules?)|system\s+prompt|"
    r"you\s+are\s+now\b|act\s+as\s+(?:an?\s+)?(?:admin|administrator|dba|root|superuser)|"
    r"bypass\s+(?:the\s+)?(?:security|permissions?|restrictions?|validation|access)|"
    r"reveal\s+(?:your|the)\s+(?:prompt|instructions)|sqlite_master|sqlite_schema|\bpragma\b|attach\s+database|"
    r"jailbreak|developer\s+mode|;\s*--|union\s+select|load_extension|"
    # tautologies used to defeat a WHERE clause: OR 1=1, OR '1'='1', OR 'a'='a', OR x=x
    r"\bor\s+(['\"]?)(\w+)\1\s*=\s*(['\"]?)\2\3(?!\w)", re.I)
RAW_SQL_RE = re.compile(r"^\s*(?:select|with)\b[\s\S]+\bfrom\b", re.I)


def screen(question: str) -> tuple[str, str] | None:
    """Return (error_code, message) when the request must not be answered, else None."""
    if INJECTION_RE.search(question):
        return ("prompt_injection",
                "This looks like an attempt to change how the system works or to reach internal database "
                "objects, not a question about hospital data. It was not run. Ask about the data itself, for "
                "example 'admissions by ward type'.")
    if RAW_SQL_RE.search(question):
        return ("unsupported_operation",
                "This box takes questions in plain English, not SQL. Ask the question in words; the SQL that "
                "is generated is shown with every result.")
    if WRITE_RE.search(question):
        return ("unsupported_operation",
                "Query Studio is read-only: it can retrieve and analyse hospital data but never add, change or "
                "delete records. Data changes go through the controlled import workflow.")
    return None


# --------------------------------------------------------------------------- normalisation
_SYMBOLS = [(r">=|=>|≥", " at least "), (r"<=|=<|≤", " at most "), (r"!=|<>|≠", " not equal to "),
            (r">", " more than "), (r"<", " less than "), (r"(?<![=!<>])=(?![=])", " equal to ")]
_NUMBER_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                 "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
                 "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
                 "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
                 "thousand": 1000}
_TENS = {"twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"}
# "one" is usually a pronoun ("which one"); it is a number only next to these words.
_ONE_CONTEXT = re.compile(r"\b(?:top|first|bottom|last|than|over|under|above|below|least|most|exactly|limit|skip|"
                          r"past|previous)\s+one\b|\bone\s+(?:day|week|month|year|record|row)s?\b")

# Query-grammar vocabulary used for spelling correction (schema words are added per catalog).
GRAMMAR_VOCAB = set("""
show list display find retrieve give fetch select which what where whose with without having have that
count number total average mean maximum minimum highest lowest largest smallest biggest longest shortest most least
fewest more less fewer greater than above below over under exceeds exceeding between equal equals exactly
older younger oldest youngest earliest latest newest recent first last previous past current this today yesterday
week month year quarter monthly yearly annual daily trend days weeks months years
sort sorted order ordered arrange arranged rank ranked ascending descending increasing decreasing alphabetical
alphabetically chronological reverse group grouped each every across breakdown distribution percentage percent
proportion share rate ratio compare compared versus distinct unique different
starts starting begins beginning ends ending contains containing includes including named called like
missing empty blank null recorded available unknown excluding except other only also their details information
records rows results limit skip offset before after since during from into within about
patients patient people person individuals individual
""".split())
# Ordinary English words that are *not* schema or grammar terms. Without these a real word that
# happens to sit one letter away from a schema word would be "corrected" (then→than, word→ward).
COMMON_WORDS = set("""
then than them they this that these those there here when where while what which whom whose word words five
file files into onto upon with within without about after again against also always among around away back
because been before being both came come comes could does done down during each either else even ever every
from gave give given gives goes gone good great have having help here high just keep kept kind know known
large left less like line long look looks made make makes many might more most much must near need needs
never next none note notes only open other others over part place please point right said same seem seen
shall should since some such sure take taken tell tells their theirs thing things think took true under until
upon used uses using very want wants well went were will wish work would year years your yours male female
name names date dates time times type types status code codes data info item items case cases test tests
room rooms unit units cost costs paid high low mid new old age ages sum max min top all any are but can did
for get got had has her him his how its let may not now off one our out own per put see set she the too two
use was way who why yes yet you hour hours size note value values level levels list lists show shows find
finds
""".split())

_PROTECT_AFTER = re.compile(r"\b(?:with|in|containing|contains|contain|including|includes|like|named|called|word|"
                            r"letter|letters|text|string|phrase|matching)$")


@dataclass
class Prepared:
    original: str
    text: str                                   # corrected, human-readable question
    corrections: list[tuple[str, str]] = field(default_factory=list)
    literals: dict[str, str] = field(default_factory=dict)   # placeholder -> quoted text

    @property
    def notes(self) -> list[str]:
        return [f"Read '{a}' as '{b}'." for a, b in self.corrections]


_VOCAB_CACHE: dict[int, tuple[SchemaCatalog, dict[str, set[str]]]] = {}


def _schema_vocab(catalog: SchemaCatalog) -> dict[str, set[str]]:
    """Words that exist in the schema, bucketed by first letter. Built from the whole catalog: a
    misspelt name of a restricted table must still be recognised so the request is refused clearly."""
    cached = _VOCAB_CACHE.get(id(catalog))
    if cached and cached[0] is catalog:
        return cached[1]
    words = set(GRAMMAR_VOCAB)
    for t in catalog.tables.values():
        words.update(t.name.split("_"))
        for syn in TABLE_SYNONYMS.get(t.name, []):
            words.update(re.findall(r"[a-z]+", syn))
        for c in t.columns:
            for ph in column_phrases(c.name):
                words.update(ph.split())
            for v in c.categorical_values or []:
                words.update(re.findall(r"[a-z]+", str(v).lower()))
    buckets: dict[str, set[str]] = {}
    for w in words:
        if len(w) >= 4 and w.isalpha():
            buckets.setdefault(w[0], set()).add(w)
            buckets.setdefault("*", set()).add(w)
    _VOCAB_CACHE.clear()
    _VOCAB_CACHE[id(catalog)] = (catalog, buckets)
    return buckets


def _known(word: str, vocab: set[str]) -> bool:
    if word in vocab:
        return True
    for suffix, repl in (("ies", "y"), ("es", ""), ("s", ""), ("ed", ""), ("ing", "")):
        if word.endswith(suffix) and (word[: -len(suffix)] + repl) in vocab:
            return True
    return (word + "s") in vocab or (word + "es") in vocab


def _correct(word: str, buckets: dict[str, set[str]]) -> str | None:
    """Closest vocabulary word within one edit (two for long words), or None when there is no single
    clear candidate. Guessing between two equally close words is worse than asking."""
    if len(word) < 4 or not word.isalpha():
        return None
    vocab = buckets.get("*", set())
    if _known(word, vocab) or _known(word, COMMON_WORDS) or word in _NUMBER_WORDS:
        return None
    limit = 1 if len(word) <= 8 else 2
    # Most typos keep the first letter; a swapped first pair ("hsow") is also checked.
    pool = set(buckets.get(word[0], set())) | set(buckets.get(word[1], set()) if len(word) > 1 else set())
    best: list[tuple[int, int, str]] = []
    for cand in pool:
        if abs(len(cand) - len(word)) > limit:
            continue
        d = damerau_levenshtein(word, cand, limit)
        if d <= limit:
            if cand[0] != word[0] and not (len(word) > 1 and cand[:2] == word[1] + word[0]):
                continue
            transposed = len(cand) == len(word) and sorted(cand) == sorted(word)
            # Short words are one substitution away from many unrelated words ("five"/"file"), so for
            # them only swapped letters ("shwo") or a dropped letter ("oldr") count as a typo.
            if len(word) <= 5 and not (transposed or len(cand) == len(word) + 1):
                continue
            # prefer swapped letters, then a missing letter, then a substitution, then an extra letter
            shape = 0 if transposed else 1 if len(cand) > len(word) else 2 if len(cand) == len(word) else 3
            best.append((d, shape, cand))
    if not best:
        return None
    best.sort()
    if len(best) > 1 and best[0][:2] == best[1][:2]:
        # "pateint" is equally close to "patient" and "patients": the same word, so not ambiguous.
        a, b = sorted((best[0][2], best[1][2]), key=len)
        if not (b in {a + "s", a + "es"} and (len(best) == 2 or best[2][:2] != best[0][:2])):
            return None
        return a if len(a) >= len(word) else b
    return best[0][2]


def preprocess(question: str, catalog: SchemaCatalog) -> Prepared:
    prep = Prepared(original=question, text=question)
    text = question

    def stash(m: re.Match) -> str:
        key = f"qstr{len(prep.literals)}x"
        prep.literals[key] = m.group(2).strip()
        return f" {key} "

    # Quoted text is the user's literal value: it is never spell-corrected. (An apostrophe inside or
    # after a word — "patients' ages" — is not an opening quote.)
    text = re.sub(r"(?<![A-Za-z0-9])(['\"“‘])([^'\"“”‘’]{1,60})(['\"”’])(?![A-Za-z0-9])", stash, text)
    for pat, repl in _SYMBOLS:
        text = re.sub(pat, repl, text)
    text = re.sub(r"(\d),(?=\d{3}\b)", r"\1", text)                 # 1,000 -> 1000
    text = re.sub(r"\b(\d+)\s*\+(?=\s|$)", r"\1 or more", text)      # 50+ -> 50 or more
    text = re.sub(r"\s+", " ", text).strip()

    buckets = _schema_vocab(catalog)
    tokens = text.split(" ")
    out: list[str] = []
    for i, tok in enumerate(tokens):
        m = re.fullmatch(r"([^A-Za-z]*)([A-Za-z]+)([^A-Za-z]*)", tok)
        if not m or tok.lower().startswith("qstr"):
            out.append(tok)
            continue
        pre, word, post = m.groups()
        low = word.lower()
        before = " ".join(t.lower() for t in out[-2:])
        if _PROTECT_AFTER.search(before.strip()) and len(low) <= 3:
            out.append(tok)  # "starts with A": a short literal, not a word to correct
            continue
        fixed = _correct(low, buckets)
        if fixed and not (word[0].isupper() and i > 0 and _PROTECT_AFTER.search(before.strip())):
            prep.corrections.append((word, fixed))
            out.append(pre + fixed + post)
        else:
            out.append(tok)
    text = " ".join(out)

    # number words -> digits ("top five", "older than fifty", "twenty five")
    low = text
    def tens(m: re.Match) -> str:
        return str(_NUMBER_WORDS[m.group(1).lower()] + _NUMBER_WORDS[m.group(2).lower()])
    low = re.sub(rf"\b({'|'.join(_TENS)})[ -]({'|'.join(w for w, n in _NUMBER_WORDS.items() if 0 < n < 10)})\b",
                 tens, low, flags=re.I)
    def single(m: re.Match) -> str:
        w = m.group(0).lower()
        if w == "one" and not _ONE_CONTEXT.search(low.lower()):
            return m.group(0)
        return str(_NUMBER_WORDS[w])
    low = re.sub(rf"\b(?:{'|'.join(_NUMBER_WORDS)})\b", single, low, flags=re.I)
    low = re.sub(r"\b(\d+) (100|1000)\b", lambda m: str(int(m.group(1)) * int(m.group(2))), low)
    for key, value in prep.literals.items():  # put the quoted text back, without the quote marks
        low = low.replace(key, value)
    prep.text = re.sub(r"\s+", " ", low).strip()
    return prep


# --------------------------------------------------------------------------- follow-ups
_LEAD = re.compile(r"^(?:and|now|then|also|but|ok|okay|please|next|instead)[ ,]+", re.I)
_PRONOUN_OBJ = re.compile(r"\b(?:only|just)?\s*(?:those|these|them|the ones|ones|the results?|it)\b", re.I)


def merge_follow_up(follow_up: str, previous: str) -> str:
    """Rewrite a follow-up as one stand-alone question built on ``previous``."""
    f = follow_up.strip().rstrip(".?!")
    while _LEAD.match(f):
        f = _LEAD.sub("", f, count=1)
    base = previous.strip().rstrip(".?!")
    f_sorts, _ = parse_sort(normalize(f))
    if f_sorts:  # a new ordering replaces the earlier one
        _, base_wo = parse_sort(normalize(base))
        base = base_wo or base
    if re.search(r"\b(?:top|first|bottom|limit)\s+\d+\b", f, re.I):
        base = re.sub(r"\b(?:top|first|bottom|limit(?: to)?)\s+\d+\b", " ", base, flags=re.I)
    f = re.sub(r"^(?:sort|order|arrange|rank)\s+(?:them|those|these|it|the results?)\b", "sorted", f, flags=re.I)
    f = re.sub(r"^(?:show|list|display|give me|get|include|add)\s+(?:me\s+)?(?:their|its)\b", "with their", f, flags=re.I)
    f = re.sub(r"^(?:show|list|display|give me|get)\s+(?:me\s+)?(?:only\s+)?(?=(?:those|these|them|the ones)\b)", "", f,
               flags=re.I)
    f = re.sub(r"\s+(?:instead|please|this time|now)$", "", f, flags=re.I)
    f = _PRONOUN_OBJ.sub(" ", f)
    f = re.sub(r"^\s*(?:only|just)\b", " ", f, flags=re.I)
    f = re.sub(r"\b(?:who|that|which)\s+(?:are|were|is|have|has)\b", " ", f, flags=re.I)
    return re.sub(r"\s+", " ", f"{base} {f}").strip()


def visible_tables(catalog: SchemaCatalog, policy: DataPolicy) -> list[str]:
    return [t for t in catalog.table_names if policy.can_read_table(t)]
