import re
import unicodedata
from difflib import SequenceMatcher

from datasketch import MinHash, MinHashLSH


NUM_PERM = 128


def normalize_doi(doi):
    if not doi:
        return ""
    value = str(doi).strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "doi:"):
        if value.startswith(prefix):
            value = value[len(prefix):]
    return value.strip().rstrip("/")


def normalize_arxiv_id(arxiv_id):
    if not arxiv_id:
        return ""
    value = str(arxiv_id).strip().lower()
    if "/abs/" in value:
        value = value.split("/abs/", 1)[1]
    if "/pdf/" in value:
        value = value.split("/pdf/", 1)[1]
    value = value.replace(".pdf", "")
    if value.startswith("arxiv:"):
        value = value[6:]
    # Strip trailing version suffix (e.g., 2305.12345v2 -> 2305.12345)
    value = re.sub(r"v\d+$", "", value)
    return value.strip()


def normalize_title(title):
    if not title:
        return ""
    text = unicodedata.normalize("NFKD", str(title)).encode("ascii", "ignore").decode("ascii")
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def normalize_author_name(name):
    """
    Entity-resolution canonical key for author name variants:
    'Ashish Vaswani', 'A. Vaswani', 'Vaswani, Ashish' -> ('vaswani', 'a').
    """
    if not name:
        return ("", "")
    clean = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode("ascii")
    clean = clean.lower().strip()
    if "," in clean:
        parts = [p.strip() for p in clean.split(",", 1)]
        surname = re.sub(r"[^a-z]", "", parts[0].split()[-1]) if parts[0] else ""
        first_part = re.sub(r"[^a-z]", "", parts[1].split()[0]) if len(parts) > 1 and parts[1].split() else ""
        return (surname, first_part[:1])
    tokens = [re.sub(r"[^a-z]", "", t) for t in clean.split()]
    tokens = [t for t in tokens if t]
    if not tokens:
        return ("", "")
    if len(tokens) == 1:
        return (tokens[0], "")
    return (tokens[-1], tokens[0][:1])


def author_overlap_score(authors_a, authors_b):
    """
    Jaccard similarity on entity-resolved (surname, first_initial) author keys.
    Handles 'J. Smith' vs 'John Smith' vs 'Smith, J.'.
    """
    keys_a = {normalize_author_name(a) for a in (authors_a or []) if a}
    keys_b = {normalize_author_name(b) for b in (authors_b or []) if b}
    keys_a.discard(("", ""))
    keys_b.discard(("", ""))
    if not keys_a or not keys_b:
        return 0.0
    # Match either full (surname, initial) or surname-only when initial missing
    inter = len(keys_a & keys_b)
    union = len(keys_a | keys_b)
    return inter / union if union else 0.0


def build_shingles(text):
    norm = normalize_title(text)
    if not norm:
        return set()
    shingles = set()
    words = norm.split()
    for w in words:
        shingles.add(f"w:{w}")
    for i in range(len(words) - 1):
        shingles.add(f"b:{words[i]}_{words[i + 1]}")
    padded = f" {norm} "
    for i in range(max(0, len(padded) - 2)):
        shingles.add(f"c:{padded[i:i + 3]}")
    return shingles


def build_minhash(text, num_perm=NUM_PERM):
    mh = MinHash(num_perm=num_perm)
    for sh in build_shingles(text):
        mh.update(sh.encode("utf-8"))
    return mh


def title_similarity(title_a, title_b):
    na = normalize_title(title_a)
    nb = normalize_title(title_b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


class PaperDeduplicator:
    """
    Multi-stage entity resolution & near-duplicate detector for scholarly records:
      Stage 1: Exact normalized DOI match
      Stage 2: Exact normalized arXiv ID match
      Stage 3: Exact normalized title match
      Stage 4: MinHash + LSH candidate retrieval + Jaccard/Sequence + Author entity resolution
    """

    def __init__(self, lsh_threshold=0.55, num_perm=NUM_PERM):
        self.num_perm = num_perm
        self.lsh = MinHashLSH(threshold=lsh_threshold, num_perm=num_perm)
        self.doi_map = {}
        self.arxiv_map = {}
        self.norm_title_map = {}
        self.records = {}
        self.minhashes = {}

    def index_record(self, key, title, doi="", arxiv_id="", authors=None):
        norm_t = normalize_title(title)
        norm_d = normalize_doi(doi)
        norm_a = normalize_arxiv_id(arxiv_id)
        mh = build_minhash(title, self.num_perm)

        self.records[key] = {
            "key": key,
            "title": title,
            "normalized_title": norm_t,
            "doi": norm_d,
            "arxiv_id": norm_a,
            "authors": authors or [],
        }
        self.minhashes[key] = mh

        if norm_d:
            self.doi_map[norm_d] = key
        if norm_a:
            self.arxiv_map[norm_a] = key
        if norm_t:
            self.norm_title_map[norm_t] = key

        str_key = str(key)
        try:
            self.lsh.insert(str_key, mh)
        except ValueError:
            # Already inserted
            pass

    def find_match(self, title, doi="", arxiv_id="", authors=None):
        """
        Returns (matched_key, method, similarity_score) or (None, None, 0.0).
        """
        norm_d = normalize_doi(doi)
        if norm_d and norm_d in self.doi_map:
            return self.doi_map[norm_d], "exact_doi", 1.0

        norm_a = normalize_arxiv_id(arxiv_id)
        if norm_a and norm_a in self.arxiv_map:
            return self.arxiv_map[norm_a], "exact_arxiv", 1.0

        norm_t = normalize_title(title)
        if norm_t and norm_t in self.norm_title_map:
            return self.norm_title_map[norm_t], "minhash_lsh", 1.0

        if not norm_t:
            return None, None, 0.0

        mh = build_minhash(title, self.num_perm)
        candidate_keys = self.lsh.query(mh)

        best_key = None
        best_score = 0.0
        best_method = None

        for str_key in candidate_keys:
            # Map back to original key type
            rec = self.records.get(str_key)
            if rec is None:
                try:
                    rec = self.records.get(int(str_key))
                except ValueError:
                    continue
            if rec is None:
                continue

            orig_key = rec["key"]
            jacc = mh.jaccard(self.minhashes[orig_key])
            seq_sim = title_similarity(title, rec["title"])
            auth_sim = author_overlap_score(authors, rec["authors"])

            # Combined entity-resolution decision
            is_near_dup = False
            method = "minhash_lsh"
            score = max(jacc, seq_sim)

            if jacc >= 0.72 or seq_sim >= 0.86:
                is_near_dup = True
                method = "minhash_lsh"
                score = round(0.5 * jacc + 0.5 * seq_sim, 4)
            elif (jacc >= 0.50 or seq_sim >= 0.72) and auth_sim >= 0.45:
                is_near_dup = True
                method = "title_author_fuzzy"
                score = round(0.45 * seq_sim + 0.30 * jacc + 0.25 * auth_sim, 4)

            if is_near_dup and score > best_score:
                best_key = orig_key
                best_score = score
                best_method = method

        return best_key, best_method, best_score
