import os
import time
from dotenv import load_dotenv
from flask import Flask, request, session, jsonify, render_template
from azure.identity import DefaultAzureCredential
from azure.ai.projects import AIProjectClient
from azure.ai.agents.models import ListSortOrder
from azure.core.exceptions import HttpResponseError

# -----------------------------
# 환경설정
# -----------------------------
load_dotenv()

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "dev-secret")

# Azure AI Foundry Project 엔드포인트 + 기본 자격증명
# AZURE_PROJECT_ENDPOINT 예: https://<resource>.services.ai.azure.com/api/projects/<project>
client = AIProjectClient(
    credential=DefaultAzureCredential(),
    endpoint=os.environ["AZURE_PROJECT_ENDPOINT"],
)

# 포털에서 만든 메인 에이전트 ID
AGENT_ID = os.environ["AGENT_ID"]

# -----------------------------
# Thread 관리
# -----------------------------
def get_thread_id():
    """세션별로 단일 Thread 유지"""
    if "thread_id" not in session:
        thread = client.agents.threads.create()
        session["thread_id"] = thread.id
    return session["thread_id"]

# -----------------------------
# Run 동시성 제어 유틸
# -----------------------------
_TERMINAL = {"completed", "failed", "expired", "cancelled", "incomplete"}

def _has_active_run(thread_id: str) -> bool:
    """해당 Thread에 활성(대기/진행/액션요구) Run이 존재하는지 확인"""
    runs = client.agents.runs.list(thread_id=thread_id)
    for r in runs:
        if getattr(r, "status", "") in ("queued", "in_progress", "requires_action"):
            return True
    return False

def _wait_no_active_run(thread_id: str, max_wait_sec: int = 180, sleep: float = 1.0) -> bool:
    """활성 Run이 사라질 때까지 대기"""
    start = time.time()
    while time.time() - start < max_wait_sec:
        if not _has_active_run(thread_id):
            return True
        time.sleep(sleep)
    return False

def _poll_run(thread_id: str, run_id: str, max_wait_sec: int = 300, sleep: float = 1.0):
    """Run이 종료 상태가 될 때까지 폴링"""
    start = time.time()
    last = None
    while time.time() - start < max_wait_sec:
        last = client.agents.runs.get(thread_id=thread_id, run_id=run_id)
        if getattr(last, "status", "") in _TERMINAL:
            return last
        time.sleep(sleep)
    return last

# -----------------------------
# 라우팅
# -----------------------------
@app.route("/")
def index():
    return render_template("chat.html")

@app.route("/send", methods=["POST"])
def send():
    # 프런트에서 필터가 오면 message 앞에 주석 형식으로 합성해 전달(모델 프롬프트 힌트용)
    user_text = request.form.get("message", "").strip()
    area = request.form.get("area", "").strip()
    category = request.form.get("category", "").strip()
    price = request.form.get("price", "").strip()
    purpose = request.form.get("purpose", "").strip()

    # 선택된 필터가 있다면 프롬프트에 메타 태그로 삽입(모델이 조건을 더 잘 반영)
    filter_hint = []
    if area: filter_hint.append(f"지역={area}")
    if category: filter_hint.append(f"종류={category}")
    if price: filter_hint.append(f"예산={price}")
    if purpose: filter_hint.append(f"상황={purpose}")
    if filter_hint:
        user_text = f"[필터] " + ", ".join(filter_hint) + "\n" + f"[질문] {user_text or '성남 맛집 추천 부탁해'}"

    files = request.files.getlist("files")
    thread_id = get_thread_id()

    # 1) 기존 활성 Run 종료 대기
    if not _wait_no_active_run(thread_id, max_wait_sec=180):
        return jsonify({"error": "이전 요청이 아직 처리 중입니다. 잠시 후 다시 시도해 주세요."}), 429

    # 2) 첨부파일 업로드
    attachments = []
    for f in files:
        if not f or not f.filename:
            continue
        up = client.files.upload_and_poll(
            file_name=f.filename,
            file_content=f.read(),
            purpose="assistants",
        )
        attachments.append({"file_id": up.id})

    # 3) 메시지 추가 → Run 생성 → 폴링 (충돌 시 1회 재시도)
    try:
        client.agents.messages.create(
            thread_id=thread_id,
            role="user",
            content=user_text,
            attachments=attachments or None,
        )
        run = client.agents.runs.create(thread_id=thread_id, agent_id=AGENT_ID)
        run = _poll_run(thread_id, run.id, max_wait_sec=300)

    except HttpResponseError as e:
        # "active run" 충돌 방지 재시도
        if "active run" in str(e).lower():
            _wait_no_active_run(thread_id, max_wait_sec=120)
            client.agents.messages.create(
                thread_id=thread_id,
                role="user",
                content=user_text,
                attachments=attachments or None,
            )
            run = client.agents.runs.create(thread_id=thread_id, agent_id=AGENT_ID)
            run = _poll_run(thread_id, run.id, max_wait_sec=300)
        else:
            return jsonify({"error": f"오류: {e}"}), 500

    if getattr(run, "status", "") == "failed":
        return jsonify({"error": str(run.last_error)}), 500

    # 4) 전체 메시지 반환(간단 렌더를 위해 텍스트만 취합)
    msgs = client.agents.messages.list(thread_id=thread_id, order=ListSortOrder.ASCENDING)
    ui_messages = []
    for m in msgs:
        text = ""
        if getattr(m, "text", None):
            text = m.text
        elif getattr(m, "text_messages", None):
            text = m.text_messages[-1].text.value
        ui_messages.append({"role": m.role, "content": text})

    return jsonify({"messages": ui_messages})

@app.route("/reset", methods=["POST"])
def reset():
    session.pop("thread_id", None)
    return jsonify({"ok": True})

if __name__ == "__main__":
    app.run(port=5000, debug=True)
