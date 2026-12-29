# Thiết kế nâng cấp Nori thành Agentic RAG có giới hạn

Ngày: 29/12/2026. Trạng thái: **đề xuất, chờ duyệt; chưa triển khai**.

## 1. Mục tiêu và bằng chứng hiện tại

Mục tiêu là tăng độ đúng và độ đủ của câu trả lời có nhiều tài liệu, giảm nhận định không có bằng chứng, giải thích được nguồn và nguyên nhân dừng. Không đặt mục tiêu loại bỏ hoàn toàn ảo giác hoặc dùng số lượng agent làm thước đo chất lượng.

API/CLI thực tế gọi `AgenticRAG.ainvoke → _ainvoke`, tìm nguồn một lượt, sau đó kiểm chứng và có thể sửa đáp án một lần. Các node cuối router là lớp tương thích, chưa phải StateGraph thực thi. Hai lỗi đã tái hiện: hit đúng mất trong expansion và quote đảo phủ định vẫn qua overlap check. Runtime trước đó: 58 tests pass; indexing giả thành công; API fallback extractive; chẩn đoán có provider 503. Xem `artifacts/runtime-audit-20261229-report.md` và `artifacts/agentic-upgrade-code-map-20261229.md`.

## 2. Các phương án và lựa chọn đề xuất

| Phương án | Phạm vi | Đánh đổi |
|---|---|---|
| A. Chỉ sửa reliability | Fix evidence/quote/provider/eval, giữ retrieval một lượt | Ít thay đổi; chưa giải quyết truy xuất bổ sung theo phần câu hỏi thiếu |
| B. Agentic có giới hạn — đề xuất | A + query plan + coverage + một vòng retrieval bổ sung + trace | Có quyết định thích ứng, đo được ngân sách; tăng call có kiểm soát cho câu khó |
| C. Nhiều agent tự do | Planner/researcher/critic độc lập, nhiều vòng và công cụ mở | Nhiều thay đổi, khó quy nguyên nhân, độ trễ/chi phí khó kiểm soát trước khi baseline đáng tin |

Chọn B cho đồ án. Giữ FastAPI, PostgreSQL/pgvector, Neo4j/Graphiti và adapter provider hiện tại. Biểu diễn bước xử lý bằng state/schema rõ ràng trong app hiện hữu trước; không thêm dependency chỉ để đổi tên kiến trúc. LangGraph đang có trong môi trường nhưng chưa được khai báo trong requirements; nếu chọn dùng StateGraph chính thức ở bước sau phải khóa dependency và giữ cùng interface API/CLI. Agentic là hành vi quyết định dựa trên kết quả quan sát, không bắt buộc nhiều tiến trình hay framework cụ thể.

## 3. Luồng đề xuất

```mermaid
flowchart TD
    Q[Câu hỏi và lịch sử hội thoại] --> P[Lập kế hoạch câu hỏi có giới hạn]
    P --> R[Truy xuất theo từng phần: lexical/vector/graph]
    R --> E[Giữ chunk gốc và provenance; hợp nhất nguồn]
    E --> C[Đánh giá độ đủ bằng chứng và xung đột]
    C -->|Đủ hoặc chỉ đủ một phần| G[Sinh claims có ID và trích dẫn]
    C -->|Thiếu và còn ngân sách| W[Viết lại phần truy vấn thiếu]
    W --> R
    C -->|Không có nguồn hoặc hết ngân sách| A[Thông báo thiếu bằng chứng]
    G --> V[Kiểm tra span và từng claim]
    V -->|Đạt| O[Trả lời kèm nguồn và trạng thái]
    V -->|Lỗi bản nháp và còn một lượt sửa| F[Sửa bản nháp]
    F --> V
    V -->|Chưa xác nhận| X[Trả bằng chứng gốc hoặc phần đã kiểm chứng]
```

Mọi cạnh quay lại chịu RunBudget; sơ đồ không cho phép vòng lặp vô hạn. Evidence gap dẫn đến retrieval, lỗi format dẫn đến repair, lỗi provider dẫn đến trạng thái lỗi phù hợp. Không sửa câu hỏi hoặc tìm lại để né 401/403/429/quota. Không tự thêm web search vào `/api/query`: mode hỏi tài liệu vẫn chỉ dùng tài liệu đã được cho phép.

Thứ tự quyết định coverage là cố định:

| Điều kiện | Hành động |
|---|---|
| Partial/missing, gap có thể truy xuất, chưa lặp query/evidence và còn budget | Truy xuất bổ sung trước khi sinh đáp án |
| Có ít nhất một phần supported, không thể truy xuất thêm hoặc hết budget | Sinh phần supported; liệt kê phần missing/conflicting; không gọi đó là câu trả lời đầy đủ |
| Không có phần supported sau khi hết khả năng truy xuất | Trả no_evidence hoặc unavailable theo tình trạng dịch vụ; không khẳng định corpus không có thông tin khi retriever lỗi |
| Tất cả phần cần trả lời đều supported | Sinh đáp án đầy đủ rồi kiểm chứng |

Test phải bao phủ ba nhánh partial/missing đầu bảng và phân biệt empty result với tool failure. `coverage_status`/`missing_subquestion_ids` độc lập với `answer_mode`: một đáp án được kiểm chứng từng claim vẫn có thể chỉ trả lời một phần.

## 4. Hợp đồng dữ liệu

- **QueryPlan**: original_query, intent, subquestions[{id, question, depends_on}], optional as_of, budget. Câu đơn có fast path, không bắt buộc thêm planner call. Câu nhiều bước có tối đa ba phần ở cấu hình khởi đầu. Planner output là dữ liệu JSON đã validate, không có quyền sinh code hay gọi công cụ ngoài allowlist.
- **EvidenceRecord**: evidence_id, document_id, content_hash, chunk_index/char_start/char_end khi xác minh được, exact_text, retrieval_methods, rank/score, optional graph episode/edge IDs. Không bịa offset cho dữ liệu legacy. Evidence identity phân biệt các đoạn khác nhau trong cùng tài liệu.
- **CoverageAssessment**: mỗi subquestion có evidence_ids, status supported/partial/missing/conflicting và gap_type. Có nguồn liên quan chưa đồng nghĩa đủ để trả lời. Không dùng điểm tự tin của model làm bảo đảm.
- **GeneratedClaim**: claim_id, subquestion_id, text, evidence_ids, quote_spans. Số học cần operands có nguồn, đơn vị, phép tính cho phép và kết quả Decimal; không `eval` biểu thức do LLM tạo.
- **VerificationResult**: đúng một verdict cho mỗi claim_id; reject missing/duplicate/unknown IDs. Quote kiểm tra trước, entailment kiểm tra sau. Quote chính xác không tự chứng minh paraphrase đúng nghĩa.
- **RunEvent**: run_id, stage, round, status, duration_ms, evidence_ids/count, error_category, budget_consumed, stop_reason. Chỉ là dấu vết thao tác công khai; không thu/lưu chuỗi suy nghĩ riêng của model.

Giữ trường `answer`, `sources`, `conversation_id`, `answer_mode` cho client cũ; bổ sung dữ liệu dưới trường versioned tùy chọn. Chuẩn hóa nguồn một lần cho API, CLI và evaluator. Metadata run cần lưu bền vững để mở lại hội thoại vẫn thấy outcome/model/lỗi; migration phải additive và có rollback.

Chính sách trace đề xuất: events chỉ lưu các trường RunEvent đã liệt kê, outcome/model identifiers và tenant/conversation/run IDs; không thêm bản sao raw prompt, query, tài liệu hoặc provider error body vào event log. Evidence snapshot của hội thoại theo cơ chế sources hiện có; event chỉ tham chiếu evidence IDs/hash. Run metadata phải truy xuất theo cùng tenant/conversation scope, có regression test chống đọc chéo tenant. Đây là demo localhost chưa có authentication: tenant filter không được mô tả thành phân quyền người dùng. Diagnostic events giữ tối đa 30 ngày ở cấu hình khởi đầu; conversation outcome giữ theo vòng đời hội thoại. Cleanup chỉ xóa metadata hết hạn theo scope, không xóa tài liệu hay nguồn hội thoại. Persistence/retention và cơ chế auth nếu mở nhiều người dùng thuộc phase 3, cần migration và kiểm chứng riêng.

## 5. Chính sách evidence và grounding

1. Giữ các hit nguyên gốc trước khi mở rộng; nhiều hit cùng tài liệu không bị gộp mất. Context budget phân bổ theo các subquestion, loại trùng ở mức đoạn. Đo cả recall của retriever và tỷ lệ đoạn đúng còn sống trong context.
2. Quote chỉ được chuẩn hóa Unicode/khoảng trắng theo quy tắc có ánh xạ về nguồn; giữ phủ định, dấu âm, dấu thập phân và đơn vị. Không dùng overlap từ vựng để chấp nhận nguyên văn. Claim tổng hợp có thể dẫn nhiều span riêng thay vì ghép thành một quote giả.
3. Verifier nhận claims có ID và kiểm đủ từng claim. Nếu một phần chưa đủ nguồn, câu trả lời chỉ khẳng định phần có bằng chứng và nêu rõ phần thiếu.
4. Phân biệt ba việc: sửa query để tìm nguồn, sửa claim để khớp nguồn, và xử lý lỗi dịch vụ. Không dùng cùng một vòng retry cho cả ba.
5. Nguồn và nội dung hội thoại là dữ liệu không tin cậy; không được thay đổi tool permissions, tenant, provider, budget hoặc chỉ dẫn hệ thống. Không gọi đường dẫn/URL hay thực thi nội dung lấy từ tài liệu.

## 6. Multi-hop và thời gian

Với câu hỏi liên kết nhiều hồ sơ, planner xác định thông tin cần chứng minh và phụ thuộc. Chỉ dùng thực thể trích từ bằng chứng đã có để mở bước phụ thuộc; một lời khẳng định trước của model không tự trở thành sự thật. Graph edges hỗ trợ tìm tài liệu, kết luận vẫn truy được về episode và văn bản gốc trong đúng tenant.

Tách ngày văn bản, ngày có hiệu lực và quan hệ supersedes/scope. Không dùng năm hardcode hoặc quy tắc văn bản mới luôn thắng. Chỉ tự chọn phiên bản khi có đủ bằng chứng thay thế cùng phạm vi; nếu thiếu, trả hai nguồn và nêu xung đột. Câu hỏi as_of cần xét ngày hiệu lực phù hợp; graph temporal fields phải được giữ nếu adapter hỗ trợ. Metadata chưa có được ghi unknown, không suy ra từ ngày upload.

Reranker/contextual chunk metadata là thử nghiệm ở phase sau: so sánh với RRF hiện có trên tập giữ lại trước khi chọn model/package. Đổi embedding phải có index/version riêng và reindex có kiểm soát; vector 3072 chiều hiện hữu không được trộn với model khác chỉ vì cùng số chiều.

## 7. Ngân sách khởi đầu và dừng

Các số sau là cấu hình đề xuất cần đo, không phải kết quả tối ưu:

- Tối đa 3 subquestions trong toàn request và 2 retrieval rounds tổng. Một semaphore chung giới hạn 2 retriever adapter invocations đang hoạt động, tính cả lexical/vector/graph của mọi subquestion; không cấp hai slot riêng cho từng pipeline.
- Tối đa 12 document IDs khác nhau được nhận vào evidence set qua toàn request, không reset theo round; tổng context cuối tối đa 24000 ký tự qua toàn request, không phải 24000 mỗi round. Hai reference hops là giới hạn mỗi đường mở rộng. Candidate scan của lexical hiện hữu chưa có hard limit số tài liệu đọc; không gọi giới hạn evidence này là giới hạn toàn bộ DB work. Test hai rounds phải kiểm tra union IDs/context cap, dedup span, fairness giữa các phần và concurrency/cancel.
- Tối đa 8 LLM calls toàn request: gồm plan/coverage/generation/verifier/repair và mọi provider attempt. Bộ đếm phải ở adapter chung; không có retry ẩn vượt cap. Chỉ một repair đáp án.
- Deadline truyền xuyên suốt từ API, không mặc định mỗi node được toàn timeout. Timeout của thread không chứng minh HTTP/DB bên trong đã hủy; cần timeout ở client/statement và trạng thái in-flight phù hợp.
- Dừng khi đủ coverage, không có evidence mới ở mức đoạn, query lặp, hết calls/context/deadline hoặc lỗi quyền/quota. Retry transient chỉ hữu hạn trong thời gian còn lại, cùng provider đã chọn; không tự đổi provider hoặc tải model.

Đo chi phí khi provider cung cấp usage; phần thiếu ghi unavailable. Không hứa hard cost cap nếu runner/SDK không thực thi được.

## 8. Phạm vi triển khai theo phase

| Phase | Tệp chính | Kết quả và gate |
|---|---|---|
| 1. Bảo toàn bằng chứng | agents/tools.py, agents/critic.py, agents/router.py, backend/tests | Giữ hit dài; quote span; claim ID; errors/quota policy. Các regression phủ định/ngưỡng/omitted claim/tenant đạt; test hiện tại không hồi quy |
| 2. Điều phối thích ứng | thêm agents/contracts.py và orchestration module theo ranh giới nhỏ; router.py, config.py, main.py/schemas.py khi cần | QueryPlan/Coverage/RunBudget; retrieval bổ sung đúng gap; stop reasons; mock test đếm calls và branches; API/CLI dùng cùng entrypoint |
| 3. Đo và vận hành | backend/scripts, evaluator mới versioned, persistence/schema migration additive, frontend API/types và trạng thái | Eval lấy đúng sources; không trộn simulated/live; outcome được lưu; jobs có recovery; startup/stop ownership và compose localhost |
| 4. Thử nghiệm retrieval/model | adapter Graphiti, ingestion chunker, eval ablations | Rerank/contextual metadata/embedding và nâng Graphiti chỉ sau backup, smoke trên DB bản sao, restore test và số đo trước/sau |

Không thay `.env`, provider, volume, dữ liệu gốc hay nội dung luận văn trong phase 1–2. Không cài package hoặc đổi schema bắt buộc nếu chưa chuẩn bị kế hoạch rollback. Các sửa startup bảo mật có thể triển khai riêng, không trộn chúng vào kết quả chất lượng RAG.

## 9. Đánh giá cho đồ án

Bộ `data/demo-doanh-nghiep/minh-an/evaluation/cases.json` có 20 case với expected answers/source IDs và nhiều nhóm câu hỏi. Dùng làm development/regression set, không gọi là held-out sau khi đã dùng để điều chỉnh prompt. Tạo bộ giữ lại riêng, không dùng trong tuning; thêm long-doc hit, phủ định, vai trò, số/ngưỡng, temporal scope, thiếu một phần, prompt injection và lỗi provider.

So sánh trên cùng corpus snapshot, model sinh/embedding và ngân sách: lexical/vector, hybrid một lượt, hybrid + verification, conditional retrieval. Tách bài đo retrieval khỏi bài đo generation; báo cấu hình/calls khi biến số không thể giữ bằng nhau. Không dùng số liệu mock hoặc simulation thay live khi live lỗi.

Đo: document/chunk recall@K, precision/MRR, evidence survival, coverage từng phần, answer correctness, unsupported-claim rate, citation span validity, abstention đúng/sai, verified/extractive/no_evidence/error rates, latency p50/p95 và calls/usage. Judge LLM chỉ hỗ trợ; các lỗi phủ định/ngưỡng/thời gian và mẫu kết quả phải có human review. Correctness khác groundedness: nguồn sai hoặc lỗi thời vẫn có thể tạo câu trả lời faithful nhưng sai yêu cầu.

Gate phase 1–2: toàn regression trọng yếu đạt, không vượt budget/tenant, không drop hit chuẩn; live smoke trả trạng thái trung thực và đủ provenance. Hiệu quả chất lượng chỉ được kết luận sau phép đo trước/sau; không đặt sẵn mục tiêu phần trăm để rồi suy thành kết quả.

Đối với đồ án, đóng góp dự kiến là thiết kế/tích hợp và đánh giá pipeline có truy vết trên corpus tiếng Việt; chưa có bằng chứng để tuyên bố thuật toán mới. Ba câu hỏi thực nghiệm có thể kiểm định: (H1) conditional retrieval tăng coverage ở câu multi-hop so với một lượt với cùng trần calls; (H2) bảo toàn hit + exact-span/claim-ID guards giảm lỗi evidence bị mất và quote sai; (H3) temporal scope/supersession giảm chọn nhầm phiên bản so với recency boost. Mỗi câu hỏi cần ablation tương ứng, kiểm tra độ đúng độc lập và báo tradeoff latency/calls; kết quả không cải thiện cũng phải được ghi nhận.

## 10. Rollback, giới hạn và việc cần duyệt

Code thay đổi nhỏ theo phase, giữ diff độc lập và cấu hình tắt adaptive retrieval quay về baseline đã được vá grounding. Không dùng baseline còn lỗi quote làm rollback an toàn. Tệp đang có thay đổi của người dùng được giữ nguyên. Dữ liệu/Graphiti nâng phiên bản cần snapshot, migration thử và phục hồi trên bản sao; không chạy trực tiếp database gốc.

Cần duyệt phương án B và phạm vi phase 1–2 để bắt đầu sửa code. Phần thiết kế này là kết quả phân tích, không phải bằng chứng các tính năng đã được triển khai. Các thông số budget, reranker và cách lưu metadata dài hạn sẽ được điều chỉnh theo kết quả thử, mọi thay đổi scope/provider cần được nêu rõ.

Nguồn và đối chiếu chi tiết: `artifacts/agentic-rag-research-20261229.md`.
