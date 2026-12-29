import asyncio
import logging
import os
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from backend.app.config import settings
from backend.app.schemas import Base, Document, DocumentChunk
from backend.app.ingestion.chunker import DocumentChunker
from backend.app.ingestion.graph_extractor import graph_extractor

logger=logging.getLogger(__name__)
engine=create_engine(settings.postgres_url,pool_pre_ping=True,connect_args={'connect_timeout':5})
SessionLocal=sessionmaker(bind=engine,expire_on_commit=False)
def _neo4j_configured():
    uri = (settings.NEO4J_URI or '').strip()
    if not uri or not settings.NEO4J_PASSWORD:
        return False
    if os.getenv('VERCEL') and ('localhost' in uri or '127.0.0.1' in uri):
        return False
    return True

def init_db():
    try:
        with engine.begin() as conn:
            conn.execute(text('CREATE EXTENSION IF NOT EXISTS vector'))
        Base.metadata.create_all(engine)
    except Exception:
        if os.getenv('VERCEL'):
            logger.warning('Database initialization deferred until DATABASE_URL is configured')
            return
        raise
    # pgvector HNSW supports up to 2000 dims for `vector`, and up to 4000 dims for `halfvec`.
    # Use a best-effort expression index so 3072-dim embeddings stay fast as the corpus grows.
    try:
        with engine.begin() as conn:
            conn.execute(text(
                'CREATE INDEX IF NOT EXISTS idx_document_chunks_embedding_halfvec_hnsw '
                'ON document_chunks USING hnsw ((embedding::halfvec(3072)) halfvec_cosine_ops)'
            ))
    except Exception:
        logger.warning('Could not ensure halfvec HNSW index on document_chunks')

def recover_stuck_documents():
    """Clear documents left in 'processing' after an abrupt process shutdown."""
    try:
        with SessionLocal() as db:
            docs = db.query(Document).filter(Document.metadata_json['status'].astext == 'processing').all()
            for doc in docs:
                meta = doc.metadata_json or {}
                doc.metadata_json = {**meta, 'status': 'ready' if meta.get('vector_status') == 'ready' else 'text_only',
                                     'recovery_note': 'interrupted_indexing'}
            if docs:
                db.commit()
                logger.info('Recovered %d interrupted indexing document(s)', len(docs))
    except Exception:
        logger.warning('Document recovery check skipped')
def get_db():
    with SessionLocal() as db: yield db

def tenant_filter(query, tenant_id):
    if tenant_id: return query.filter(Document.metadata_json['tenant_id'].astext == tenant_id)
    return query.filter(Document.metadata_json['tenant_id'].astext.is_(None))

async def index_document(doc_id):
    with SessionLocal() as db:
        doc=db.get(Document,doc_id)
        if not doc: return
        content,title,tenant=doc.content,doc.title,(doc.metadata_json or {}).get('tenant_id')
    vector_status,graph_status='failed','failed'
    episode=None
    try:
        chunks=await asyncio.wait_for(asyncio.to_thread(DocumentChunker().chunk_and_embed,content,title),timeout=120)
        with SessionLocal() as db:
            if not db.get(Document,doc_id): return
            db.query(DocumentChunk).filter_by(document_id=doc_id).delete()
            db.add_all([DocumentChunk(document_id=doc_id,**chunk) for chunk in chunks])
            db.commit()
        vector_status='ready'
    except Exception:
        logger.warning('Vector indexing unavailable for document %s',doc_id)
    if _neo4j_configured():
        try:
            from backend.app.agents.tools import extract_document_date
            ref_date=extract_document_date(title,content)
            episode=await asyncio.wait_for(graph_extractor.add_episode(title,content,group_id=tenant or 'global',reference_time=ref_date),timeout=90)
            graph_status='ready'
        except Exception:
            logger.warning('Graph indexing unavailable for document %s',doc_id)
    else:
        graph_status='disabled'
    with SessionLocal() as db:
        doc=db.get(Document,doc_id)
        if doc:
            doc.metadata_json={**(doc.metadata_json or {}),'vector_status':vector_status,'graph_status':graph_status,'graphiti_episode_uuid':episode,'status':'ready' if vector_status=='ready' else 'text_only'}
            db.commit()

class DatabaseSyncManager:
    async def ingest_document(self,db,title,content,tenant_id=None,index=True):
        doc=Document(title=title,content=content,metadata_json={'tenant_id':tenant_id,'status':'processing','graphiti_episode_uuid':None})
        db.add(doc); db.commit(); db.refresh(doc)
        if index:
            await index_document(doc.id)
            db.refresh(doc)
        return doc
    async def delete_document(self,db,doc_id):
        doc=db.get(Document,doc_id)
        if not doc: return False
        episode=(doc.metadata_json or {}).get('graphiti_episode_uuid')
        if episode: await asyncio.wait_for(graph_extractor.remove_episode(episode),timeout=15)
        db.delete(doc); db.commit()
        return True

db_sync_manager=DatabaseSyncManager()
