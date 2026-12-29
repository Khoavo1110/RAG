import asyncio
import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from backend.app.schemas import Document, DocumentChunk
from backend.app.ingestion.database_sync import SessionLocal, tenant_filter
from backend.app.ingestion.chunker import DocumentChunker
from backend.app.ingestion.graph_extractor import graph_extractor

STOP=set('va la cua cho cac mot nhung voi duoc trong co toi ban nay gi nao the de ve hay bao nhieu theo giua khi den sau truoc tai tu nhu'.split())
def tokens(text):
    folded=unicodedata.normalize('NFD',text.lower()).replace('đ','d')
    return [x for x in re.findall(r'[a-z0-9]+',''.join(c for c in folded if not unicodedata.combining(c))) if x not in STOP and len(x)>1]

def _accent_tokens(text):
    nfc=unicodedata.normalize('NFC',text.lower())
    return {t for t in re.findall(r'[^\W_]+',nfc) if len(t)>1}

def lexical_search(query,tenant_id=None,limit=12):
    with SessionLocal() as db:
        docs=tenant_filter(db.query(Document),tenant_id).all()
        chunker=DocumentChunker()
        corpus=[dict(title=d.title,document_id=d.id,content=c,chunk_index=i,source_type='text')
                for d in docs for i,c in enumerate(chunker.split_text(d.content))]
    terms=set(tokens(query))
    accent_terms=_accent_tokens(query)
    if not terms or not corpus: return []
    counts=[Counter(tokens(c['title']+' '+c['content'])) for c in corpus]
    lengths=[sum(c.values()) for c in counts]
    avg=(sum(lengths)/len(counts)) or 1
    doc_freq=Counter()
    for count in counts:
        for term in terms:
            if count[term]:
                doc_freq[term]+=1
    n_docs=len(counts)
    idf_map={term:math.log(1+(n_docs-doc_freq[term]+0.5)/(doc_freq[term]+0.5)) for term in terms}
    ranked=[]
    for chunk,count,length in zip(corpus,counts,lengths):
        score=0.0
        for term in terms:
            tf=count[term]
            if tf:
                score+=idf_map[term]*tf*2.2/(tf+1.2*(0.25+0.75*length/avg))
        if score>0:
            # Small tie-breaker for exact Vietnamese diacritics (e.g. "mã" vs "ma").
            chunk_accent=_accent_tokens(chunk['title']+' '+chunk['content'])
            if accent_terms:
                overlap=len(accent_terms.intersection(chunk_accent))/len(accent_terms)
                score*=1.0+0.08*overlap
            ranked.append({**chunk,'score':round(score,4)})
    return sorted(ranked,key=lambda c:c['score'],reverse=True)[:limit]

def vector_search_tool(db,query,tenant_id=None,limit=12):
    from sqlalchemy import cast
    vector=DocumentChunker().generate_embeddings([query])[0]
    try:
        dialect=db.get_bind().dialect.name
    except Exception:
        dialect=''
    if dialect=='postgresql':
        # Match the halfvec(3072) HNSW expression index created in init_db().
        from pgvector.sqlalchemy import HALFVEC
        distance=cast(DocumentChunk.embedding,HALFVEC(3072)).cosine_distance(vector)
    else:
        distance=DocumentChunk.embedding.cosine_distance(vector)
    rows=tenant_filter(db.query(DocumentChunk,distance.label('distance')).join(Document),tenant_id).order_by(distance).limit(limit).all()
    return [dict(title=c.document.title,document_id=c.document_id,content=c.content,chunk_index=c.chunk_index,source_type='vector',score=round(1-d,4)) for c,d in rows if d<0.65]

def vector_search(query,tenant_id):
    with SessionLocal() as db: return vector_search_tool(db,query,tenant_id,limit=12)

async def graph_search_tool(db,query,tenant_id=None):
    groups=[tenant_id] if tenant_id else None
    edges=await asyncio.wait_for(graph_extractor.graphiti.search(query,group_ids=groups),timeout=12)
    edges=edges.edges if hasattr(edges,'edges') else edges
    docs=tenant_filter(db.query(Document),tenant_id).all()
    allowed={(d.metadata_json or {}).get('graphiti_episode_uuid') for d in docs}-{None}
    facts=[dict(fact=e.fact,episodes=e.episodes,source_node_uuid=e.source_node_uuid,target_node_uuid=e.target_node_uuid,
                valid_at=str(getattr(e,'valid_at',None)) if getattr(e,'valid_at',None) else None,
                invalid_at=str(getattr(e,'invalid_at',None)) if getattr(e,'invalid_at',None) else None,
                expired_at=str(getattr(e,'expired_at',None)) if getattr(e,'expired_at',None) else None)
           for e in edges if allowed.intersection(e.episodes)]
    return dict(source_type='graph',context_string='\n'.join(f['fact'] for f in facts),raw_facts=facts)

async def graph_search(query,tenant_id):
    with SessionLocal() as db: return await graph_search_tool(db, query, tenant_id)


import datetime
from typing import Optional

CODE = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+\b")
ENTITY_REGEX = re.compile(r'\b[A-ZĐÀ-Ỵ][a-zđà-ỵ]+(?:\s+[A-ZĐÀ-Ỵ][a-zđà-ỵ]+){1,3}\b')
# Generic standalone uppercase identifiers (project/org names), never fragments of hyphenated codes.
UPPER_TERM_REGEX = re.compile(r'(?<![A-Za-z0-9-])([A-Z][A-Z0-9]{2,})(?![A-Za-z0-9-])')
DATE_PATTERN = re.compile(r'\b(?:ngày\s+)?(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b', re.IGNORECASE)
AMENDMENT_INDICATORS = ('cr-', 'steer-', 'thay đổi', 'điều chỉnh', 'sửa đổi', 'biên bản', 'phụ lục', 'bổ sung', 'cập nhật', 'amendment', 'addendum', 'errata', 'revision')
GENERIC_UPPER_STOP = {'VAT', 'SLA', 'KPI', 'API', 'URL', 'PDF', 'TXT', 'DOCX', 'JSON', 'SQL', 'RAG', 'LLM', 'CPU', 'RAM', 'HTTP', 'HTTPS', 'UTF', 'UAT', 'ID'}


def extract_document_date(title: str, content: str = "") -> Optional[datetime.date]:
    """Extract explicit full dates (with year) from a document title or opening header."""
    header = (content or "").split('\n', 2)[:2]
    text_to_check = f"{title} " + " ".join(header)
    matches = DATE_PATTERN.findall(text_to_check)
    dates = []
    for d, m, y in matches:
        day, month, year = int(d), int(m), int(y)
        if year < 100:
            year += 2000
        try:
            if 1900 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31:
                dates.append(datetime.date(year, month, day))
        except ValueError:
            continue
    return max(dates) if dates else None


def is_amendment_doc(title: str, content: str = "") -> bool:
    """Detect whether a document appears to revise or supersede an earlier record."""
    t = (title + ' ' + (content[:250] if content else '')).lower()
    return any(ind in t for ind in AMENDMENT_INDICATORS)


def scoped_documents(tenant_id):
    with SessionLocal() as db:
        return tenant_filter(db.query(Document), tenant_id).all()


def has_graph_data(tenant_id=None) -> bool:
    """Return True only if at least one document in this workspace has a Graphiti episode."""
    try:
        with SessionLocal() as db:
            return (
                tenant_filter(db.query(Document.id), tenant_id)
                .filter(Document.metadata_json['graphiti_episode_uuid'].astext.isnot(None))
                .first()
                is not None
            )
    except Exception:
        return False


def fuse_sources(vector, lexical):
    """Rank documents without dropping distinct passages from either retriever.

    Recency is a retrieval heuristic only; it is not a truth/supersession verdict.
    """
    scores, records = {}, {}
    for ranked in (vector, lexical):
        seen = set()
        for rank, source in enumerate(ranked, 1):
            key = source.get('document_id')
            if not key:
                continue
            if key not in seen:
                seen.add(key)
                scores[key] = scores.get(key, 0) + 1 / (60 + rank)
            digest = hashlib.sha256(source.get('content', '').encode()).hexdigest()
            # Repeated text can occur at several positions in one document.
            # Fusion has no original document to verify offsets against, so keep
            # well-formed supplied coordinates distinct; expansion validates
            # each coordinate against the original before publishing evidence.
            start = source.get('char_start')
            end = source.get('char_end', start + len(source.get('content', ''))
                             if isinstance(start, int) else None)
            span = (start, end) if (isinstance(start, int) and start >= 0
                                  and isinstance(end, int)
                                  and end == start + len(source.get('content', ''))) else None
            passage_key = (key, source.get('chunk_index'), digest, span)
            record = records.setdefault(passage_key, dict(source, content_hash=digest,
                                                        retrieval_methods=[]))
            methods = source.get('retrieval_methods') or [source.get('source_type', 'text')]
            record['retrieval_methods'] = list(dict.fromkeys(record['retrieval_methods'] + methods))

    # Moderate, corpus-relative retrieval heuristic: favor amendment records or
    # documents with explicitly newer dates inside the current candidate pool.
    doc_dates = {}
    doc_amend = {}
    for key in scores:
        doc_records = [rec for passage_key, rec in records.items() if passage_key[0] == key]
        title = doc_records[0].get('title', '')
        first_chunk = min(doc_records, key=lambda r: r.get('chunk_index') if isinstance(r.get('chunk_index'), int) else 0)
        content = first_chunk.get('content', '')
        doc_dates[key] = extract_document_date(title, content)
        doc_amend[key] = is_amendment_doc(title, content)
    known_dates = sorted(d for d in doc_dates.values() if d is not None)
    median_date = known_dates[(len(known_dates) - 1) // 2] if len(known_dates) >= 2 else None
    for key, score in list(scores.items()):
        d = doc_dates[key]
        if doc_amend[key] or (median_date is not None and d is not None and d > median_date):
            scores[key] = score * 1.15

    return [dict(record, fusion_score=scores[key[0]])
            for key, record in sorted(records.items(), key=lambda item: -scores[item[0][0]])]


def evidence_window(content, query, limit=2400):
    """Return one contiguous original passage, never a stitched synthetic quote."""
    if limit <= 0:
        return ''
    if len(content) <= limit:
        return content
    terms = set(tokens(query))
    candidates = []
    offset = 0
    for paragraph in content.split('\n\n'):
        step = max(1, limit - min(100, limit // 4))
        for start in range(0, len(paragraph), step):
            end = min(len(paragraph), start + limit)
            candidates.append((offset + start, offset + end))
            if end == len(paragraph):
                break
        offset += len(paragraph) + 2
    if not candidates:
        return content[:limit]
    start, end = max(candidates, key=lambda span: len(terms.intersection(tokens(content[span[0]:span[1]]))))
    return content[start:end]


def _verified_hit_start(original, source):
    """Validate supplied offsets, then known chunk coordinates, then exact search."""
    content = source.get('content', '')
    if not content:
        return None
    offsets = [source.get('char_start')]
    index = source.get('chunk_index')
    if isinstance(index, int) and index >= 0:
        chunker = DocumentChunker()
        offsets.append(index * (chunker.chunk_size - chunker.chunk_overlap))
    for start in offsets:
        if isinstance(start, int) and start >= 0 and original[start:start + len(content)] == content:
            return start
    start = original.find(content)
    return start if start >= 0 else None


def _evidence_record(doc, source, start, end, tenant_id, graph_episodes, method):
    content = doc.content[start:end]
    digest = hashlib.sha256(content.encode()).hexdigest()
    identity = json.dumps([tenant_id, str(doc.id), start, end, digest], ensure_ascii=False, default=str)
    return dict(document_id=doc.id, title=doc.title, content=content,
                source_type=source.get('source_type', 'document'),
                retrieval_method=method,
                retrieval_methods=source.get('retrieval_methods') or [source.get('source_type', method)],
                chunk_index=source.get('chunk_index'), char_start=start, char_end=end,
                spans=[dict(start=start, end=end)], content_hash=digest,
                evidence_id=hashlib.sha256(identity.encode()).hexdigest(),
                provenance=dict(tenant_id=tenant_id, document_id=doc.id,
                                graph_episode_ids=graph_episodes))


def expand_evidence(query, tenant_id, ranked, graph_facts, max_documents=12, max_hops=2):
    """Resolve explicit references, named entities, and episode provenance inside this workspace.

    Mở rộng thực thể tên riêng (người, công ty, dự án) và mã văn bản để không bỏ sót liên kết logic đa chặng.
    """
    max_documents = max(0, min(12, max_documents))
    if not max_documents:
        return []
    docs = scoped_documents(tenant_id)
    by_id = {d.id: d for d in docs}
    codes = {}
    entities_map = {}
    for doc in docs:
        header = doc.content.split('\n', 1)[0]
        identity = doc.title.upper() + (' ' + header.upper() if header.startswith('#') else '')
        for code in CODE.findall(identity):
            codes.setdefault(code, []).append(doc.id)
            entities_map.setdefault(code, []).append(doc.id)
        # Extract domain-agnostic proper names and uppercase acronyms directly from the corpus.
        for name in ENTITY_REGEX.findall(doc.title + " " + doc.content[:400]):
            entities_map.setdefault(name.upper(), []).append(doc.id)
        for term in UPPER_TERM_REGEX.findall(identity + " " + doc.content[:400]):
            if term not in GENERIC_UPPER_STOP:
                entities_map.setdefault(term, []).append(doc.id)

    requested = set(CODE.findall(query.upper()))
    requested_names = set(name.upper() for name in ENTITY_REGEX.findall(query))
    requested_uppers = {term for term in UPPER_TERM_REGEX.findall(query) if term not in GENERIC_UPPER_STOP and term in entities_map}
    all_requested = requested | requested_names | requested_uppers

    acronyms = {word for word in UPPER_TERM_REGEX.findall(query) if word not in GENERIC_UPPER_STOP}
    catalog_terms = {t for d in docs for t in tokens(d.title + ' ' + d.content)}
    missing_acronyms = {word for word in acronyms if word.lower() not in catalog_terms}
    if len(missing_acronyms) >= 2 and missing_acronyms == acronyms:
        return []

    # Reject only explicit document codes absent from the entire workspace.
    # Anchors distinguish explicit document codes from entity names.
    # Ignore ubiquitous entity names (e.g. company name on every record) so they
    # cannot crowd out the top lexical/vector hits.
    code_anchors = [key for code in requested for key in entities_map.get(code, [])]
    selective_limit = max(3, len(docs) // 3)
    entity_anchors = [
        key for ent in (requested_names | requested_uppers)
        if 0 < len(set(entities_map.get(ent, []))) <= selective_limit
        for key in entities_map.get(ent, [])
    ]
    anchors = list(dict.fromkeys(code_anchors + entity_anchors))
    if requested and not any(code in entities_map for code in requested) and not any(code in d.content.upper() for d in docs for code in requested):
        return []

    ranked_ids = [s['document_id'] for s in ranked if s.get('document_id') in by_id]
    seeds = list(dict.fromkeys(code_anchors + ranked_ids[:6] + entity_anchors + ranked_ids[6:]))
    episodes = {episode for fact in graph_facts for episode in fact.get('episodes', [])}
    graph_ids = [d.id for d in docs if (d.metadata_json or {}).get('graphiti_episode_uuid') in episodes]
    selected = list(dict.fromkeys(seeds[:6] + graph_ids[:2]))[:max_documents]
    frontier = list(selected)
    terms = set(tokens(query))
    references = {doc.id: set(CODE.findall(doc.content.upper())) for doc in docs}
    identities = {key: {code for code, ids in codes.items() if key in ids} for key in by_id}
    rank_scores = {source['document_id']: source.get('fusion_score', 0) for source in ranked}

    for _ in range(max_hops):
        candidates = set()
        for key in frontier:
            for code in references[key]:
                candidates.update(codes.get(code, []))
            # Inverse links locate policies and minutes which cite a contract/invoice.
            candidates.update(other for other in by_id if references[other].intersection(identities[key]))
        candidates.difference_update(selected)

        def candidate_sort_key(k):
            d = by_id[k]
            kw_match = len(terms.intersection(tokens(d.title + ' ' + d.content)))
            recency = 1 if is_amendment_doc(d.title, d.content) else 0
            score = rank_scores.get(k, 0)
            return (-kw_match, -recency, -score, d.title)

        ordered = sorted(candidates, key=candidate_sort_key)
        frontier = ordered[:max_documents-len(selected)]
        selected.extend(frontier)
        if not frontier:
            break

    for key in seeds:
        if key not in selected and len(selected) < max_documents:
            selected.append(key)

    # Preserve fused retrieval relevance order (keeps MRR high) while breaking ties
    # in favor of explicit seeds and amendment/revision records.
    seed_pos = {k: idx for idx, k in enumerate(seeds)}
    def selected_order(k):
        d = by_id[k]
        is_direct = 0 if k in code_anchors else 1
        is_ranked = 0 if k in rank_scores else 1
        is_amend = 0 if is_amendment_doc(d.title, d.content) else 1
        return (is_direct, is_ranked, -rank_scores.get(k, 0), is_amend, seed_pos.get(k, len(seeds)))

    selected.sort(key=selected_order)

    # Preserve exact retrieved hits before selecting fallback windows. A later hit
    # must not be replaced by the first query-related paragraph in its document.
    passages = {}
    for key in selected:
        doc = by_id[key]
        method = 'exact' if key in anchors else 'hybrid' if key in seeds else 'reference'
        episode = (doc.metadata_json or {}).get('graphiti_episode_uuid')
        graph_episodes = [episode] if episode and episode in episodes else []
        records, seen_spans = [], set()
        for source in ranked:
            if source.get('document_id') != key:
                continue
            start = _verified_hit_start(doc.content, source)
            if start is None:
                continue
            end = start + len(source['content'])
            for part_start in range(start, end, 2400):
                part_end = min(end, part_start + 2400)
                if (part_start, part_end) not in seen_spans:
                    records.append(_evidence_record(doc, source, part_start, part_end,
                                                    tenant_id, graph_episodes, method))
                    seen_spans.add((part_start, part_end))
        if not records:
            content = evidence_window(doc.content, query, 2400)
            if content:
                start = doc.content.find(content)
                records.append(_evidence_record(doc, {}, start, start + len(content),
                                                tenant_id, graph_episodes, method))
        passages[key] = records

    # Round robin gives admitted documents a first passage before large hits use
    # the remaining context. max_documents counts unique documents, not passages.
    result, remaining = [], 24000
    for index in range(max((len(records) for records in passages.values()), default=0)):
        for key in selected:
            if index >= len(passages[key]) or remaining <= 0:
                continue
            record = passages[key][index]
            if len(record['content']) > remaining:
                record = _evidence_record(by_id[key], record, record['char_start'],
                                          record['char_start'] + remaining, tenant_id,
                                          record['provenance']['graph_episode_ids'], record['retrieval_method'])
            result.append(record)
            remaining -= len(record['content'])
    return result

