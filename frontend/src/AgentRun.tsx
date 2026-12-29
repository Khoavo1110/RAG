import type { AgentRunInfo } from './types';

const tools: Record<string, string> = { lexical: 'Từ khóa', vector: 'Ngữ nghĩa', graph: 'Quan hệ đồ thị' };
const status: Record<string, string> = { supported: 'Đủ nguồn', partial: 'Đủ một phần', missing: 'Thiếu nguồn', conflicting: 'Nguồn mâu thuẫn' };
const stops: Record<string, string> = {
  coverage_satisfied: 'Đã đủ bằng chứng cho các phần câu hỏi', coverage_incomplete: 'Chưa đủ bằng chứng để kết luận toàn bộ',
  retrieval_round_limit: 'Đã đến giới hạn tìm bổ sung', no_new_evidence: 'Lượt tìm sau không có bằng chứng mới',
  repeated_query: 'Dừng truy vấn bị lặp', assessment_invalid: 'Chưa xác nhận được độ đủ bằng chứng',
  budget_exhausted: 'Đã hết thời gian hoặc ngân sách xử lý', plan_invalid: 'Kế hoạch chưa hợp lệ; dùng tìm kiếm dự phòng',
  provider_unavailable: 'Dịch vụ mô hình tạm thời chưa khả dụng', provider_access_or_quota: 'Provider chưa cho phép tiếp tục',
};
const stages: Record<string, string> = { plan: 'Lập kế hoạch', retrieve: 'Dùng công cụ', assess: 'Đánh giá nguồn', answer: 'Tạo câu trả lời', stop: 'Dừng' };

export function AnswerStatus({ mode, partial }: { mode?: string | null; partial?: boolean }) {
  if (!mode) return null;
  const labels: Record<string, string> = { verified: 'Đã kiểm chứng theo nguồn', extractive: 'Trích bằng chứng gốc', no_evidence: 'Chưa tìm thấy bằng chứng', unavailable: 'Dịch vụ chưa sẵn sàng' };
  return <span className={`answer-status ${mode}`}>{partial ? 'Chỉ đủ bằng chứng một phần · ' : ''}{labels[mode] || mode}</span>;
}

export function AgentRun({ run }: { run: AgentRunInfo }) {
  return <details className="agent-run">
    <summary>Agent đã thực hiện {run.plan.length} bước · {run.rounds} lượt tìm</summary>
    <div className="agent-run-body">
      <p>{stops[run.stop_reason] || 'Đã hoàn tất lượt xử lý'}</p>
      <ol className="agent-plan">{run.plan.map(task => {
        const item = run.coverage.find(c => c.task_id === task.id);
        return <li key={task.id}><strong>{task.question}</strong><span>{task.tools.map(t => tools[t] || t).join(' · ')}</span><small>{item ? status[item.status] || item.status : 'Chưa đánh giá đủ nguồn'}</small></li>;
      })}</ol>
      <p className="agent-run-metrics">{run.model_calls} lần gọi mô hình · {(run.duration_ms / 1000).toFixed(1)} giây</p>
      <details><summary>Nhật ký thao tác</summary><ul>{run.events.map((event, index) => <li key={index}>{stages[event.stage] || event.stage} · lượt {event.round}{event.tools ? ` · ${event.tools.map(t => tools[t] || t).join(', ')}` : ''}{event.new_evidence !== undefined ? ` · ${event.new_evidence} đoạn mới` : ''} · {event.status}</li>)}</ul></details>
    </div>
  </details>;
}
