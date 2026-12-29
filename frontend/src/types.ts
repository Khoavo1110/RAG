export interface Source { title: string; content: string; source_type: string; document_id?: string; score?: number; context_string?: string; evidence_id?: string; char_start?: number; char_end?: number }
export interface AgentRunInfo {
  version: number; run_id: string; rounds: number; model_calls: number; stop_reason: string;
  coverage_status: string; missing_task_ids: string[]; outcome: string; duration_ms: number;
  plan: { id: string; question: string; tools: string[]; depends_on: string[] }[];
  coverage: { task_id: string; status: string; evidence_ids: string[] }[];
  events: { stage: string; status: string; round: number; elapsed_ms: number; tools?: string[]; new_evidence?: number }[];
}
export interface Message { id: string; role: 'user' | 'assistant'; text: string; sources?: Source[]; steps?: string[]; agent_run?: AgentRunInfo | null; answer_mode?: string | null; failure_reason?: string | null }
export interface Conversation { id: string; title: string; tenant_id: string | null; messages?: Message[] }
export interface Document { id: string; title: string; content: string; characters: number; created_at: string; metadata: { status?: string; vector_status?: string; graph_status?: string } | null }
export interface Health { status: string; services: { postgres: boolean; neo4j: boolean; llm: boolean }; provider: string; model: string }

export interface ModelProfile { id: string; provider: string; model: string; label: string; mode: 'local' | 'api'; configured: boolean; available?: boolean | null; status?: string }
export interface ModelCatalog { profiles: ModelProfile[]; local_default_id: string; api_default_id: string | null }
