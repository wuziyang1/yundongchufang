"""运行配置。所有可调项集中在此。"""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
FRONTEND_DIR = BASE_DIR.parent.parent / "frontend"

load_dotenv(BASE_DIR.parent / ".env")


class Settings:
    """进程级配置，启动时读取一次。"""

    llm_provider: str = os.getenv("LLM_PROVIDER", "anthropic_compatible").strip().lower()
    # 仅控制报告问答，画像评分和处方生成仍沿用原知识库要求。
    qa_rag_enabled: bool = os.getenv("QA_RAG_ENABLED", "true").strip().lower() == "true"
    qa_routing: str = os.getenv("QA_ROUTING", "native").strip().lower()
    qa_router_model: str = os.getenv("QA_ROUTER_MODEL", "").strip()
    qa_stream: bool = os.getenv("QA_STREAM", "true").strip().lower() == "true"

    # 智谱 Anthropic 兼容端点（对话模型默认配置）
    anthropic_base_url: str = os.getenv(
        "ANTHROPIC_COMPAT_BASE_URL", "https://open.bigmodel.cn/api/anthropic"
    ).strip()
    anthropic_api_key: str = os.getenv("ANTHROPIC_COMPAT_API_KEY", "").strip()
    anthropic_model: str = os.getenv("ANTHROPIC_COMPAT_MODEL", "glm-5.3").strip()

    # OpenAI 兼容端点（/v1/chat/completions）；未单独填写时回落到上面的 ANTHROPIC_COMPAT_* 配置
    openai_base_url: str = os.getenv("OPENAI_COMPAT_BASE_URL", "").strip() or anthropic_base_url
    openai_api_key: str = os.getenv("OPENAI_COMPAT_API_KEY", "").strip() or anthropic_api_key
    openai_model: str = os.getenv("OPENAI_COMPAT_MODEL", "").strip() or anthropic_model

    # 嵌入服务，默认智谱 embedding-3；EMBEDDING_API_URL 是完整接口地址，代码直接调用。
    # 密钥独立于对话模型。查询向量必须与知识库入库时的模型、维度一致（默认 embedding-3、1024 维）。
    embedding_api_url: str = os.getenv(
        "EMBEDDING_API_URL", "https://open.bigmodel.cn/api/paas/v4/embeddings"
    ).strip()
    embedding_api_key: str = os.getenv("EMBEDDING_API_KEY", "").strip()
    embedding_model: str = os.getenv("EMBEDDING_MODEL", "embedding-3").strip()
    # 知识库里记录的模型名：网关给同一模型起了别名时（如 glm-embedding-3 = 智谱 embedding-3），
    # 填原名即可沿用旧库；不填则等于 EMBEDDING_MODEL
    embedding_index_model: str = os.getenv("EMBEDDING_INDEX_MODEL", "").strip() or embedding_model
    embedding_dimensions: int = int(os.getenv("EMBEDDING_DIMENSIONS", "1024"))

    # 知识库（Milvus）：rag/ 离线入库的国家标准、指南、手册、文献。处方的专业依据只从这里取：
    # 体测评分表、权威资料摘录、可选动作都来自它。知识库不可用时处方不生成（mock 模式除外）。
    milvus_host: str = os.getenv("MILVUS_HOST", "127.0.0.1").strip()
    milvus_port: str = os.getenv("MILVUS_PORT", "19530").strip()
    milvus_user: str = os.getenv("MILVUS_USER", "").strip()
    milvus_password: str = os.getenv("MILVUS_PASSWORD", "").strip()
    milvus_database: str = os.getenv("MILVUS_DATABASE", "yundongchufang").strip()
    milvus_collection: str = os.getenv("MILVUS_COLLECTION", "knowledge_chunks").strip()
    # 一次处方的全部检索（评分表、摘录、动作）的总超时（秒）
    kb_timeout: float = float(os.getenv("KB_TIMEOUT", "20"))

    # 相关性把关：检索回来的切片是否真的回答了问题。向量相似度区分不开（相关 0.70-0.85、
    # 不相关 0.63-0.69 挨得很近），所以先用向量 + 关键词两路召回候选，再交给重排模型逐条打分，
    # 低于阈值的不注入 prompt，该问题记为「知识库未覆盖」。
    # 默认用智谱 rerank，密钥独立配置，取原始分。阈值 17；针对个人的主题（短板、健康状况）从严，
    # 再加 1。实测 20 份档案：有针对性资料的主题最高分都在 18.2 以上，没有的最高 17.7（短板）、
    # 16.4（健康状况）。换用其他重排服务或嵌入模型后分值尺度不同，须用
    # scripts/check_kb.py --all 重新标定 KB_RERANK_MIN_SCORE。
    kb_rerank_enabled: bool = os.getenv("KB_RERANK_ENABLED", "true").strip().lower() == "true"
    rerank_api_url: str = os.getenv(
        "RERANK_API_URL", "https://open.bigmodel.cn/api/paas/v4/rerank"
    ).strip()
    rerank_api_key: str = os.getenv("RERANK_API_KEY", "").strip()
    rerank_model: str = os.getenv("RERANK_MODEL", "rerank").strip()
    # 重排分数的尺度：raw = 原始分（智谱直连，带 return_raw_scores）；normalized = 只拿得到归一化分。
    # new-api 之类的中转网关会丢掉 return_raw_scores，只返回 sigmoid 后的 float32 分数，原始分高于
    # 约 16.6 的全部等于 1.0，阈值和排序都用不了。normalized 时改为按向量相似度排序与把关，
    # 重排分不是 1.0 的候选一票否决（见 services/kb/rerank.py 的 NORMALIZED_PASS）。
    rerank_score_scale: str = os.getenv("RERANK_SCORE_SCALE", "raw").strip().lower()
    kb_rerank_min_score: float = float(os.getenv("KB_RERANK_MIN_SCORE", "17"))
    # 重排关闭或不可用时退回向量相似度把关（COSINE），把关能力弱一些
    kb_dense_min_score: float = float(os.getenv("KB_DENSE_MIN_SCORE", "0.72"))

    # 可选动作的筛选：系统允许的器材范围，专项练习还要匹配学生实际器材；
    # 器材名以知识库训练手册里的写法为准
    kb_equipment: list[str] = [
        item.strip()
        for item in os.getenv("KB_EQUIPMENT", "瑜伽垫,垫子,标志线,标志碟,锥形筒,篮球,足球,高度标志物").split(",")
        if item.strip()
    ]
    # 写进 prompt 的动作条数上限；超出时优先保留针对短板检索到的动作，其余按素质类别均衡取
    kb_exercise_limit: int = int(os.getenv("KB_EXERCISE_LIMIT", "100"))

    temperature: float = float(os.getenv("LLM_TEMPERATURE", "0.3"))
    max_tokens: int = int(os.getenv("LLM_MAX_TOKENS", "65536"))
    timeout: float = float(os.getenv("LLM_TIMEOUT", "300"))
    # 思考模型开关。开启时约 80% 的输出 token 用于思考，一次完整流程从 84s 涨到 404s。
    # 开启后思考内容会流式显示在前端「AI 生成过程」面板；.env 中默认开启，代码兜底为关闭。
    thinking_enabled: bool = os.getenv("LLM_THINKING", "false").strip().lower() == "true"

    # prompt 版本号，随每份画像与处方一并返回；知识库版本用入库文档的内容指纹表示，随处方留档
    prompt_version: str = "v5.0.0"

    @property
    def milvus_uri(self) -> str:
        return f"http://{self.milvus_host}:{self.milvus_port}"

    @property
    def active_model(self) -> str:
        if self.llm_provider == "anthropic_compatible":
            return self.anthropic_model
        if self.llm_provider == "openai_compatible":
            return self.openai_model
        return "mock"

    @property
    def llm_offline(self) -> bool:
        if self.llm_provider == "mock":
            return True
        if self.llm_provider == "openai_compatible":
            return not self.openai_api_key
        return not self.anthropic_api_key


settings = Settings()
