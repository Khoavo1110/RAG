from backend.app.config import settings

class DocumentChunker:
    def __init__(self, chunk_size=900, chunk_overlap=100):
        self.chunk_size, self.chunk_overlap = chunk_size, chunk_overlap
    def split_text(self, text):
        if not text:
            return []
        size = self.chunk_size
        overlap = max(0, min(self.chunk_overlap, size - 1))
        total = len(text)
        chunks = []
        start = 0
        min_break = max(1, size // 2)
        while start < total:
            end = min(total, start + size)
            if end < total:
                window = text[start:end]
                cut = -1
                # Prefer structural boundaries (heading/paragraph -> line -> sentence -> word)
                # while keeping every emitted chunk an exact verbatim substring of `text`.
                for sep in ('\n#', '\n\n', '\n', '. ', '; ', ' '):
                    pos = window.rfind(sep, min_break)
                    if pos != -1:
                        cut = pos + (len(sep) if sep in ('. ', '; ') else 0)
                        break
                if cut > 0:
                    end = start + cut
            piece = text[start:end]
            if piece.strip():
                chunks.append(piece)
            if end >= total:
                break
            next_start = max(start + 1, end - overlap)
            if next_start > 0 and next_start < end:
                # Advance overlap start to a whitespace boundary if close so words stay intact.
                ws = text.find(' ', next_start, end)
                if ws != -1 and ws - next_start <= 40:
                    next_start = ws + 1
            start = next_start
        return chunks
    def generate_embeddings(self, texts, batch_size=32):
        if not settings.GEMINI_API_KEY: raise RuntimeError('Embedding provider is not configured')
        if not texts: return []
        step = max(1, batch_size)
        try:
            from langchain_google_genai import GoogleGenerativeAIEmbeddings
            client = GoogleGenerativeAIEmbeddings(model=settings.EMBEDDING_MODEL, google_api_key=settings.GEMINI_API_KEY)
            all_vectors = []
            for start in range(0, len(texts), step):
                batch = client.embed_documents(texts[start:start + step])
                if any(len(v) != 3072 for v in batch):
                    raise ValueError('Expected 3072-dimensional embeddings for existing database')
                all_vectors.extend(batch)
            return all_vectors
        except ImportError:
            # Lightweight REST fallback (used on serverless deployments without LangChain).
            import httpx
            model = settings.EMBEDDING_MODEL
            url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents'
            all_vectors = []
            with httpx.Client(timeout=60) as http:
                for start in range(0, len(texts), step):
                    chunk_batch = texts[start:start + step]
                    payload = {
                        'requests': [
                            {'model': f'models/{model}', 'content': {'parts': [{'text': t}]}, 'outputDimensionality': 3072}
                            for t in chunk_batch
                        ]
                    }
                    resp = http.post(url, params={'key': settings.GEMINI_API_KEY}, json=payload)
                    resp.raise_for_status()
                    vectors = [item['values'] for item in resp.json().get('embeddings', [])]
                    if len(vectors) != len(chunk_batch) or any(len(v) != 3072 for v in vectors):
                        raise ValueError('Expected 3072-dimensional embeddings for existing database')
                    all_vectors.extend(vectors)
            return all_vectors
    def chunk_and_embed(self, text, title=''):
        chunks = self.split_text(text)
        # Contextual Retrieval: prepend document title to embedded text while keeping
        # stored chunk content verbatim so exact-quote offsets remain untouched.
        embed_inputs = [f'{title}\n\n{c}' if title and not c.startswith(title) else c for c in chunks]
        return [dict(content=c, embedding=e, chunk_index=i) for i, (c, e) in enumerate(zip(chunks, self.generate_embeddings(embed_inputs)))]
