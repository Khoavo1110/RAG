from backend.app.config import settings

class DocumentChunker:
    def __init__(self, chunk_size=900, chunk_overlap=100):
        self.chunk_size, self.chunk_overlap = chunk_size, chunk_overlap
    def split_text(self, text):
        return [text[i:i+self.chunk_size] for i in range(0, len(text), self.chunk_size-self.chunk_overlap) if text[i:i+self.chunk_size].strip()]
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
