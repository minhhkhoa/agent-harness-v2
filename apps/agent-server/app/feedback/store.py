#//- kho lưu trữ feedback trên redis: enrich từ trace snapshot, tính csat, lọc/phân trang và export golden dataset
import uuid

from redis.asyncio import Redis

from app.core.enums import DEFAULT_TENANT_ID
from app.feedback.schemas import (
    CSATSummary,
    FeedbackCreateRequest,
    FeedbackListResponse,
    FeedbackRating,
    FeedbackRecord,
    GoldenCaseDTO,
    TraceSnapshotStore,
)
from app.feedback.snapshot_store import _normalize_segment

_DEFAULT_PREFIX = "agent_brain"
_DEFAULT_FEEDBACK_TTL_SECONDS = 2592000


def _compute_csat(records: list[FeedbackRecord]) -> CSATSummary:
    #//- tính tổng hợp csat trên tập bản ghi đã lọc
    total = len(records)
    up_count = sum(1 for item in records if item.rating == "up")
    down_count = total - up_count
    with_correction_count = sum(
        1 for item in records if item.corrected_answer and item.corrected_answer.strip()
    )
    csat_score = round(up_count / total, 4) if total > 0 else 0.0
    return CSATSummary(
        total=total,
        up_count=up_count,
        down_count=down_count,
        with_correction_count=with_correction_count,
        csat_score=csat_score,
    )


class RedisFeedbackStore:
    #//- lưu trữ feedback cô lập theo (project_code, tenant_id) bằng redis sorted set index + json value
    def __init__(
        self,
        redis_client: Redis,
        snapshot_store: TraceSnapshotStore | None = None,
        key_prefix: str = _DEFAULT_PREFIX,
        ttl_seconds: int = _DEFAULT_FEEDBACK_TTL_SECONDS,
    ) -> None:
        self._redis = redis_client
        self._snapshot_store = snapshot_store
        self._prefix = key_prefix.strip(":") or _DEFAULT_PREFIX
        self._ttl_seconds = max(0, int(ttl_seconds))

    def _index_key(self, project_code: str, tenant_id: str) -> str:
        project = _normalize_segment(project_code, "project_code")
        tenant = _normalize_segment(tenant_id, "tenant_id", allow_empty_default=DEFAULT_TENANT_ID)
        return f"{self._prefix}:{project}:{tenant}:feedback:index"

    def _item_key(self, project_code: str, tenant_id: str, feedback_id: str) -> str:
        project = _normalize_segment(project_code, "project_code")
        tenant = _normalize_segment(tenant_id, "tenant_id", allow_empty_default=DEFAULT_TENANT_ID)
        fid = _normalize_segment(feedback_id, "feedback_id")
        return f"{self._prefix}:{project}:{tenant}:feedback:item:{fid}"

    async def create_feedback(self, req: FeedbackCreateRequest) -> FeedbackRecord:
        #//- tạo bản ghi feedback mới và tự enrich thông tin từ TraceSnapshot cùng tenant nếu tồn tại
        project = _normalize_segment(req.project_code, "project_code")
        tenant = _normalize_segment(req.tenant_id, "tenant_id", allow_empty_default=DEFAULT_TENANT_ID)
        trace_id = _normalize_segment(req.trace_id, "trace_id")

        snapshot = None
        if self._snapshot_store is not None:
            snapshot = await self._snapshot_store.get_trace_snapshot(project, tenant, trace_id)

        feedback_id = f"fb_{uuid.uuid4().hex[:16]}"
        cleaned_reason = req.reason.strip() if req.reason and req.reason.strip() else None
        cleaned_correction = (
            req.corrected_answer.strip()
            if req.corrected_answer and req.corrected_answer.strip()
            else None
        )
        cleaned_tags = [tag.strip() for tag in req.tags if tag and tag.strip()]

        record = FeedbackRecord(
            feedback_id=feedback_id,
            trace_id=trace_id,
            project_code=project,
            tenant_id=tenant,
            rating=req.rating,
            reason=cleaned_reason,
            corrected_answer=cleaned_correction,
            user_id=req.user_id or (snapshot.user_id if snapshot else None),
            session_id=req.session_id or (snapshot.session_id if snapshot else None),
            agent_id=snapshot.agent_id if snapshot else None,
            query=snapshot.user_message if snapshot else "",
            original_answer=snapshot.reply if snapshot else "",
            intent=snapshot.intent if snapshot else None,
            selected_tools=list(snapshot.selected_tools) if snapshot else [],
            called_tools=list(snapshot.called_tools) if snapshot else [],
            hop_count=snapshot.hop_count if snapshot else 0,
            model=snapshot.model if snapshot else "",
            latency_ms=snapshot.latency_ms if snapshot else 0.0,
            snapshot_found=snapshot is not None,
            tags=cleaned_tags,
            metadata=dict(req.metadata),
        )

        item_key = self._item_key(project, tenant, feedback_id)
        index_key = self._index_key(project, tenant)
        score = record.created_at.timestamp()

        async with self._redis.pipeline(transaction=True) as pipe:
            if self._ttl_seconds > 0:
                pipe.set(item_key, record.model_dump_json(), ex=self._ttl_seconds)
            else:
                pipe.set(item_key, record.model_dump_json())
            pipe.zadd(index_key, {feedback_id: score})
            await pipe.execute()

        return record

    async def get_feedback(
        self,
        project_code: str,
        tenant_id: str,
        feedback_id: str,
    ) -> FeedbackRecord | None:
        #//- lấy chi tiết 1 feedback đúng (project_code, tenant_id)
        key = self._item_key(project_code, tenant_id, feedback_id)
        raw = await self._redis.get(key)
        if not raw:
            return None
        return FeedbackRecord.model_validate_json(raw)

    async def _load_filtered(
        self,
        project_code: str,
        tenant_id: str,
        rating: FeedbackRating | None = None,
        has_correction: bool | None = None,
    ) -> list[FeedbackRecord]:
        #//- đọc danh sách feedback mới nhất trước, tự bỏ qua item đã hết hạn ttl
        index_key = self._index_key(project_code, tenant_id)
        raw_ids = await self._redis.zrevrange(index_key, 0, -1)
        results: list[FeedbackRecord] = []
        expired_ids: list[str] = []

        for raw_id in raw_ids:
            fid = str(raw_id)
            raw = await self._redis.get(self._item_key(project_code, tenant_id, fid))
            if not raw:
                expired_ids.append(fid)
                continue
            item = FeedbackRecord.model_validate_json(raw)
            if rating is not None and item.rating != rating:
                continue
            item_has_correction = bool(item.corrected_answer and item.corrected_answer.strip())
            if has_correction is not None and item_has_correction != has_correction:
                continue
            results.append(item)

        if expired_ids:
            await self._redis.zrem(index_key, *expired_ids)
        return results

    async def list_feedback(
        self,
        project_code: str,
        tenant_id: str = DEFAULT_TENANT_ID,
        rating: FeedbackRating | None = None,
        has_correction: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> FeedbackListResponse:
        #//- liệt kê feedback có phân trang và trả kèm csat tổng hợp trên tập khớp bộ lọc
        project = _normalize_segment(project_code, "project_code")
        tenant = _normalize_segment(tenant_id, "tenant_id", allow_empty_default=DEFAULT_TENANT_ID)
        safe_limit = max(1, min(int(limit), 500))
        safe_offset = max(0, int(offset))

        matched = await self._load_filtered(
            project,
            tenant,
            rating=rating,
            has_correction=has_correction,
        )
        csat = _compute_csat(matched)
        page = matched[safe_offset : safe_offset + safe_limit]

        return FeedbackListResponse(
            project_code=project,
            tenant_id=tenant,
            total=len(matched),
            limit=safe_limit,
            offset=safe_offset,
            csat=csat,
            items=page,
        )

    async def export_golden_dataset(
        self,
        project_code: str,
        tenant_id: str = DEFAULT_TENANT_ID,
        rating: FeedbackRating | None = None,
        only_with_correction: bool = False,
        limit: int = 1000,
    ) -> list[GoldenCaseDTO]:
        #//- chuyển feedback sang danh sách test case chuẩn evals/ (ưu tiên corrected_answer)
        project = _normalize_segment(project_code, "project_code")
        tenant = _normalize_segment(tenant_id, "tenant_id", allow_empty_default=DEFAULT_TENANT_ID)
        safe_limit = max(1, min(int(limit), 5000))

        matched = await self._load_filtered(
            project,
            tenant,
            rating=rating,
            has_correction=True if only_with_correction else None,
        )
        cases: list[GoldenCaseDTO] = []
        for idx, item in enumerate(matched, start=1):
            if not item.query.strip():
                continue
            #//- ưu tiên câu trả lời đã sửa; chỉ fallback câu gốc khi rating là 'up'
            expected_answer: str | None = None
            if item.corrected_answer and item.corrected_answer.strip():
                expected_answer = item.corrected_answer.strip()
            elif item.rating == "up" and item.original_answer.strip():
                expected_answer = item.original_answer.strip()

            expected_tools = item.called_tools if item.called_tools else item.selected_tools
            cases.append(
                GoldenCaseDTO(
                    id=f"case_{idx:04d}",
                    project_code=item.project_code,
                    tenant_id=item.tenant_id,
                    query=item.query,
                    expected_intent=item.intent,
                    expected_tools=list(expected_tools),
                    expected_agent=item.agent_id,
                    expected_answer=expected_answer,
                    source_feedback_id=item.feedback_id,
                    trace_id=item.trace_id,
                    rating=item.rating,
                    reason=item.reason,
                    tags=list(item.tags),
                )
            )
            if len(cases) >= safe_limit:
                break
        return cases
