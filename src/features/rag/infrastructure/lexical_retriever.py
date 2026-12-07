import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from src.features.rag.domain.retrieval import RetrievalResult
from src.features.rag.domain.chunk_quality import is_retrievable_chunk


_LEXICAL_CACHE: Dict[
    Path,
    tuple[List[Dict[str, Any]], Counter[str], List[Counter[str]]],
] = {}


class LexicalRetriever:
    """Retrieve legal chunks using TF-IDF cosine similarity.

    This is a retrieval-only baseline for Phase 1. It deliberately does not
    create embeddings or call an external model.
    """

    token_re = re.compile(r"[a-z0-9]+")
    stop_words = {
        "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
        "how", "in", "is", "it", "of", "on", "or", "the", "to", "under",
        "what", "which", "with", "can", "i", "my", "does", "do", "this",
    }

    def __init__(self, processed_dir: str, chunks: Optional[List[Dict[str, Any]]] = None):
        self.processed_dir = Path(processed_dir)
        resolved_path = self.processed_dir.resolve()
        if chunks is not None:
            self.chunks = chunks
            self.document_frequency, self._chunk_token_counts = (
                self._build_chunk_statistics(self.chunks)
            )
        elif resolved_path in _LEXICAL_CACHE:
            (
                self.chunks,
                self.document_frequency,
                self._chunk_token_counts,
            ) = _LEXICAL_CACHE[resolved_path]
        else:
            self.chunks = self._load_chunks()
            self.document_frequency, self._chunk_token_counts = (
                self._build_chunk_statistics(self.chunks)
            )
            _LEXICAL_CACHE[resolved_path] = (
                self.chunks,
                self.document_frequency,
                self._chunk_token_counts,
            )
        self._chunk_norms: List[float] = []
        self._chunk_terms: List[Set[str]] = []
        self._chunk_field_terms: List[Tuple[Set[str], Set[str], Set[str]]] = []
        self._chunk_retrievable: List[bool] = []
        self._term_postings: Dict[str, List[Tuple[int, float]]] = {}
        self._build_search_index()

    def search(
        self,
        query: str,
        top_k: int = 5,
        jurisdiction: Optional[str] = None,
        domain: Optional[str] = None,
    ) -> List[RetrievalResult]:
        if not query.strip():
            raise ValueError("Query must contain at least one non-whitespace character")
        if top_k < 1:
            raise ValueError("top_k must be at least 1")

        query_terms = self._terms(query)
        query_vector = self._tfidf_vector(query_terms)
        query_norm = math.sqrt(sum(value * value for value in query_vector.values()))
        if not query_norm:
            return []

        dot_products: Dict[int, float] = {}
        for term, query_weight in query_vector.items():
            for chunk_index, chunk_weight in self._term_postings.get(term, []):
                dot_products[chunk_index] = (
                    dot_products.get(chunk_index, 0.0) + query_weight * chunk_weight
                )

        results: List[RetrievalResult] = []
        query_term_set = set(query_terms)
        for chunk_index, dot_product in dot_products.items():
            chunk = self.chunks[chunk_index]
            if not self._chunk_retrievable[chunk_index]:
                continue
            if jurisdiction and chunk.get("jurisdiction", "").lower() != jurisdiction.lower():
                continue
            if domain and chunk.get("domain", "").lower() != domain.lower():
                continue

            chunk_norm = self._chunk_norms[chunk_index]
            if not chunk_norm:
                continue
            similarity = dot_product / (query_norm * chunk_norm)
            title_terms, section_terms, domain_terms = self._chunk_field_terms[chunk_index]
            field_boost = (
                0.08 * len(query_term_set.intersection(title_terms))
                + 0.12 * len(query_term_set.intersection(section_terms))
                + 0.05 * len(query_term_set.intersection(domain_terms))
            )
            score = similarity + field_boost
            if score <= 0:
                continue
            matched_terms = tuple(
                sorted(set(query_vector).intersection(self._chunk_terms[chunk_index]))
            )
            results.append(
                RetrievalResult(
                    chunk=chunk,
                    score=score,
                    similarity=similarity,
                    matched_terms=matched_terms,
                )
            )

        results.sort(key=lambda result: (-result.score, result.chunk.get("chunk_id", "")))
        return results[:top_k]

    def _build_search_index(self) -> None:
        for chunk_index, counts in enumerate(self._chunk_token_counts):
            chunk = self.chunks[chunk_index]
            vector = self._tfidf_vector(counts)
            norm = math.sqrt(sum(value * value for value in vector.values()))
            self._chunk_norms.append(norm)
            self._chunk_terms.append(set(vector))
            self._chunk_retrievable.append(is_retrievable_chunk(chunk))
            self._chunk_field_terms.append(
                (
                    set(self._terms(str(chunk.get("title", "")))),
                    set(self._terms(" ".join(
                        str(chunk.get(field, ""))
                        for field in ("section", "section_title", "subsection")
                    ))),
                    set(self._terms(str(chunk.get("domain", "")))),
                )
            )
            for term, weight in vector.items():
                self._term_postings.setdefault(term, []).append((chunk_index, weight))

    def _load_chunks(self) -> List[Dict[str, Any]]:
        if not self.processed_dir.exists():
            raise FileNotFoundError(f"Processed chunk directory not found: {self.processed_dir}")
        chunks: List[Dict[str, Any]] = []
        for path in sorted(self.processed_dir.glob("*_chunks.json")):
            with path.open("r", encoding="utf-8") as file:
                loaded = json.load(file)
            if not isinstance(loaded, list):
                raise ValueError(f"Expected a JSON list in processed chunk file: {path}")
            chunks.extend(loaded)
        if not chunks:
            raise ValueError(f"No processed chunks found in: {self.processed_dir}")
        return chunks

    def _build_chunk_statistics(
        self,
        chunks: Iterable[Dict[str, Any]],
    ) -> Tuple[Counter[str], List[Counter[str]]]:
        frequency: Counter[str] = Counter()
        token_counts: List[Counter[str]] = []
        for chunk in chunks:
            counts = Counter(self._terms(self._searchable_text(chunk)))
            token_counts.append(counts)
            frequency.update(counts.keys())
        return frequency, token_counts

    def _tfidf_vector(self, terms: Iterable[str] | Counter[str]) -> Dict[str, float]:
        counts = terms if isinstance(terms, Counter) else Counter(terms)
        document_count = max(len(self.chunks), 1)
        return {
            term: count * math.log((document_count + 1) / (self.document_frequency.get(term, 0) + 1))
            for term, count in counts.items()
        }

    @classmethod
    def _terms(cls, text: str) -> List[str]:
        return [term for term in cls.token_re.findall(text.lower()) if term not in cls.stop_words]

    @staticmethod
    def _searchable_text(chunk: Dict[str, Any]) -> str:
        fields = (
            chunk.get("title", ""),
            chunk.get("domain", ""),
            chunk.get("document_type", ""),
            chunk.get("chapter", ""),
            chunk.get("section", ""),
            chunk.get("section_title", ""),
            chunk.get("subsection", ""),
            chunk.get("text", ""),
        )
        return " ".join(str(field) for field in fields if field)

    @staticmethod
    def _cosine(left: Dict[str, float], right: Dict[str, float]) -> float:
        denominator = math.sqrt(sum(value * value for value in left.values())) * math.sqrt(
            sum(value * value for value in right.values())
        )
        if denominator == 0:
            return 0.0
        numerator = sum(value * right.get(term, 0.0) for term, value in left.items())
        return numerator / denominator

    @staticmethod
    def _field_match_boost(query_terms: List[str], chunk: Dict[str, Any]) -> float:
        query_set: Set[str] = set(query_terms)
        title_terms = set(LexicalRetriever._terms(str(chunk.get("title", ""))))
        section_terms = set(LexicalRetriever._terms(" ".join(
            str(chunk.get(field, "")) for field in ("section", "section_title", "subsection")
        )))
        domain_terms = set(LexicalRetriever._terms(str(chunk.get("domain", ""))))
        return (
            0.08 * len(query_set.intersection(title_terms))
            + 0.12 * len(query_set.intersection(section_terms))
            + 0.05 * len(query_set.intersection(domain_terms))
        )