from backend.app.config import settings

class DocumentChunker:
    def __init__(self, chunk_size=900, chunk_overlap=100):
        self.chunk_size, self.chunk_overlap = chunk_size, chunk_overlap
    def split_text(self, text):
        return [text[i:i+self.chunk_size] for i in range(0, len(text), self.chunk_size-self.chunk_overlap) if text[i:i+self.chunk_size].strip()]
    def generate_embeddings(self, texts, batch_size=32):
        from langchain_google_genai import GoogleGenerativeAIEmbeddings
        if not settings.GEMINI_API_KEY: raise RuntimeError('Embedding provider is not configured')
        if not texts: return []
        client = GoogleGenerativeAIEmbeddings(model=settings.EMBEDDING_MODEL, google_api_key=settings.GEMINI_API_KEY)
        # Batch embedding requests so larger user-uploaded documents do not hit API batch limits.
        all_vectors = []
        for start in range(0, len(texts), max(1, batch_size)):
            batch = client.embed_documents(texts[start:start + max(1, batch_size)])
            if any(len(v) != 3072 for v in batch):
                raise ValueError('Expected 3072-dimensional embeddings for existing database')
            all_vectors.extend(batch)
        return all_vectors
    def chunk_and_embed(self, text, title=''):
        chunks = self.split_text(text)
        # Contextual Retrieval: prepend document title to embedded text while keeping
        # stored chunk content verbatim so exact-quote offsets remain untouched.
        embed_inputs = [f'{title}\n\n{c}' if title and not c.startswith(title) else c for c in chunks]
        return [dict(content=c, embedding=e, chunk_index=i) for i, (c, e) in enumerate(zip(chunks, self.generate_embeddings(embed_inputs)))]
