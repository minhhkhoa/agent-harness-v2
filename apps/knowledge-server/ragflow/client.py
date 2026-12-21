import httpx
from typing import Optional, List, Dict, Any
from loguru import logger
from core.config import settings


class RAGFlowClient:
    #//- client bất đồng bộ tương tác với ragflow rest api v1
    def __init__(self, api_url: Optional[str] = None, api_key: Optional[str] = None):
        self.api_url = (api_url or settings.RAGFLOW_API_URL).rstrip("/")
        self.api_key = api_key or settings.RAGFLOW_API_KEY

    def _get_headers(self) -> Dict[str, str]:
        #//- tiêu đề xác thực bearer token cho ragflow api
        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _wrap_delimiter(self, delimiter: str) -> str:
        #//- tự động bọc backtick theo yêu cầu của ragflow markdown_parser nếu chưa có
        d = (delimiter or "###").strip()
        if not (d.startswith("`") and d.endswith("`")):
            d = f"`{d}`"
        return d

    async def update_dataset_parser_config(
        self, dataset_id: str, delimiter: str = "`###`"
    ) -> bool:
        #//- cập nhật cấu hình delimiter và chunk_token_num cho dataset đã tồn tại
        headers = self._get_headers()
        clean_delimiter = self._wrap_delimiter(delimiter)
        chunk_token_num = getattr(settings, "RAGFLOW_CHUNK_TOKEN_NUM", 10)
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.put(
                f"{self.api_url}/api/v1/datasets/{dataset_id}",
                headers=headers,
                json={
                    "parser_config": {
                        "delimiter": clean_delimiter,
                        "chunk_token_num": chunk_token_num,
                    }
                },
            )
            return res.status_code == 200 and res.json().get("code") == 0

    async def get_or_create_dataset(self, name: str, delimiter: str = "`###`") -> str:
        #//- lấy dataset id đã có hoặc tạo mới nếu chưa tồn tại với delimiter chuẩn
        headers = self._get_headers()
        clean_delimiter = self._wrap_delimiter(delimiter)
        chunk_token_num = getattr(settings, "RAGFLOW_CHUNK_TOKEN_NUM", 10)

        async with httpx.AsyncClient(timeout=15.0) as client:
            #//- kiểm tra danh sách dataset hiện có
            list_res = await client.get(
                f"{self.api_url}/api/v1/datasets", headers=headers, params={"page_size": 100}
            )
            if list_res.status_code == 200:
                payload = list_res.json()
                datasets = payload.get("data", [])
                if isinstance(datasets, list):
                    for ds in datasets:
                        if ds.get("name") == name:
                            ds_id = ds.get("id")
                            #//- tự động cập nhật parser delimiter và chunk_token_num nếu chưa khớp
                            curr_delimiter = ds.get("parser_config", {}).get("delimiter", "")
                            curr_token_num = ds.get("parser_config", {}).get("chunk_token_num")
                            if curr_delimiter != clean_delimiter or curr_token_num != chunk_token_num:
                                try:
                                    await client.put(
                                        f"{self.api_url}/api/v1/datasets/{ds_id}",
                                        headers=headers,
                                        json={
                                            "parser_config": {
                                                "delimiter": clean_delimiter,
                                                "chunk_token_num": chunk_token_num,
                                            }
                                        },
                                    )
                                except Exception as e:
                                    logger.warning(f"Không thể cập nhật delimiter cho dataset {ds_id}: {e}")
                            return ds_id

            #//- tạo dataset mới với cấu hình delimiter và chunk_token_num mong muốn
            create_payload = {
                "name": name,
                "chunk_method": "naive",
                "parser_config": {
                    "delimiter": clean_delimiter,
                    "chunk_token_num": chunk_token_num,
                },
            }
            create_res = await client.post(
                f"{self.api_url}/api/v1/datasets",
                json=create_payload,
                headers=headers,
            )
            create_res.raise_for_status()
            res_data = create_res.json()
            if res_data.get("code") == 0:
                ds_id = res_data["data"]["id"]
                #//- cập nhật trực tiếp parser_config qua PUT để ragflow lưu đúng delimiter vào database
                await self.update_dataset_parser_config(ds_id, clean_delimiter)
                return ds_id
            raise RuntimeError(f"RAGFlow tạo dataset thất bại: {res_data}")

    async def upload_document(
        self, dataset_id: str, filename: str, content: bytes, delimiter: str = "`###`"
    ) -> str:
        #//- tải file markdown hoặc văn bản lên dataset của ragflow và gắn cấu hình delimiter
        headers = self._get_headers()
        clean_delimiter = self._wrap_delimiter(delimiter)
        chunk_token_num = getattr(settings, "RAGFLOW_CHUNK_TOKEN_NUM", 10)
        files = {"file": (filename, content, "text/markdown")}
        async with httpx.AsyncClient(timeout=30.0) as client:
            res = await client.post(
                f"{self.api_url}/api/v1/datasets/{dataset_id}/documents",
                headers=headers,
                files=files,
            )
            res.raise_for_status()
            res_data = res.json()
            if res_data.get("code") == 0 and res_data.get("data"):
                doc_id = res_data["data"][0]["id"]
                #//- đồng bộ parser_config delimiter và chunk_token_num cho tài liệu vừa nạp
                try:
                    await client.put(
                        f"{self.api_url}/api/v1/datasets/{dataset_id}/documents/{doc_id}",
                        headers=headers,
                        json={
                            "parser_config": {
                                "delimiter": clean_delimiter,
                                "chunk_token_num": chunk_token_num,
                            }
                        },
                    )
                except Exception as e:
                    logger.warning(f"Không thể cập nhật delimiter cho document {doc_id}: {e}")
                return doc_id
            raise RuntimeError(f"RAGFlow upload document thất bại: {res_data}")

    async def trigger_chunking(self, dataset_id: str, document_ids: List[str]) -> bool:
        #//- kích hoạt tiến trình băm chunk và sinh vector embedding trên ragflow
        headers = self._get_headers()
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.post(
                f"{self.api_url}/api/v1/datasets/{dataset_id}/chunks",
                headers=headers,
                json={"document_ids": document_ids},
            )
            res.raise_for_status()
            return res.json().get("code") == 0

    async def get_document_info(
        self, dataset_id: str, document_id: str
    ) -> Optional[Dict[str, Any]]:
        #//- lấy thông tin chi tiết tiến độ xử lý và số lượng chunk của tài liệu
        headers = self._get_headers()
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.get(
                f"{self.api_url}/api/v1/datasets/{dataset_id}/documents",
                headers=headers,
            )
            if res.status_code == 200:
                docs = res.json().get("data", {}).get("docs", [])
                for doc in docs:
                    if doc.get("id") == document_id:
                        return doc
            return None


    async def delete_documents(self, dataset_id: str, document_ids: List[str]) -> bool:
        #//- xóa danh sách tài liệu trong dataset trên ragflow
        headers = self._get_headers()
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.request(
                "DELETE",
                f"{self.api_url}/api/v1/datasets/{dataset_id}/documents",
                headers=headers,
                json={"ids": document_ids},
            )
            return res.status_code == 200 and res.json().get("code") == 0

    async def delete_dataset(self, dataset_ids: List[str]) -> bool:
        #//- xóa dataset trên ragflow
        headers = self._get_headers()
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.request(
                "DELETE",
                f"{self.api_url}/api/v1/datasets",
                headers=headers,
                json={"ids": dataset_ids},
            )
            return res.status_code == 200 and res.json().get("code") == 0

    async def get_document_chunks(
        self, dataset_id: str, document_id: str, page: int = 1, page_size: int = 30
    ) -> Dict[str, Any]:
        #//- lấy danh sách các chunk đã cắt kèm chi tiết token của tài liệu
        headers = self._get_headers()
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.get(
                f"{self.api_url}/api/v1/datasets/{dataset_id}/documents/{document_id}/chunks",
                headers=headers,
                params={"page": page, "page_size": page_size},
            )
            res.raise_for_status()
            data = res.json()
            if data.get("code") == 0:
                return data.get("data", {})
            return {}

    async def retrieve(
        self,
        question: str,
        dataset_ids: List[str],
        top_k: int = 4,
        similarity_threshold: float = 0.2,
        vector_similarity_weight: float = 0.75,
    ) -> Dict[str, Any]:
        #//- tìm kiếm tương đồng ngữ nghĩa trên ragflow với hybrid search
        headers = self._get_headers()
        payload = {
            "question": question,
            "dataset_ids": dataset_ids,
            "top_k": top_k,
            "similarity_threshold": similarity_threshold,
            "vector_similarity_weight": vector_similarity_weight,
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            res = await client.post(
                f"{self.api_url}/api/v1/retrieval",
                headers=headers,
                json=payload,
            )
            res.raise_for_status()
            data = res.json()
            if data.get("code") == 0:
                return data.get("data", {})
            raise RuntimeError(f"RAGFlow retrieval thất bại: {data.get('message')}")

    async def create_chunk(
        self, dataset_id: str, document_id: str, content: str
    ) -> Dict[str, Any]:
        #//- tạo mới một chunk văn bản đơn lẻ cho tài liệu trên ragflow
        headers = self._get_headers()
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.post(
                f"{self.api_url}/api/v1/datasets/{dataset_id}/documents/{document_id}/chunks",
                headers=headers,
                json={"content": content},
            )
            res.raise_for_status()
            data = res.json()
            if data.get("code") == 0:
                return data.get("data", {})
            raise RuntimeError(f"RAGFlow tạo chunk thất bại: {data.get('message')}")

    async def update_chunk(
        self, dataset_id: str, document_id: str, chunk_id: str, content: str
    ) -> bool:
        #//- cập nhật nội dung của một chunk đã tồn tại trên ragflow
        headers = self._get_headers()
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.put(
                f"{self.api_url}/api/v1/datasets/{dataset_id}/documents/{document_id}/chunks/{chunk_id}",
                headers=headers,
                json={"content": content},
            )
            res.raise_for_status()
            data = res.json()
            return data.get("code") == 0

    async def delete_chunks_by_ids(
        self, dataset_id: str, document_id: str, chunk_ids: List[str]
    ) -> bool:
        #//- xóa danh sách các chunk theo danh sách id trên ragflow
        headers = self._get_headers()
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.request(
                "DELETE",
                f"{self.api_url}/api/v1/datasets/{dataset_id}/documents/{document_id}/chunks",
                headers=headers,
                json={"chunk_ids": chunk_ids},
            )
            res.raise_for_status()
            data = res.json()
            return data.get("code") == 0

