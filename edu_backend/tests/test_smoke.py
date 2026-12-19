"""eduTrack 백엔드 통합 스모크 테스트.

서버를 따로 띄우지 않고 FastAPI TestClient로 임시 SQLite DB에서
강사·학생 핵심 흐름(가입 → 자료 업로드 → 게시판 → 과제 제출 → 채점)을 검증한다.
실행: cd edu_backend && pytest -q
"""
import os
import uuid

import pytest


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("db") / "test.db"
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    os.environ["AUTO_CREATE_TABLES"] = "true"
    os.environ["SEED_ON_STARTUP"] = "true"
    os.environ["JWT_SECRET"] = "test-secret"

    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as c:
        yield c


def _signup(client, role, **extra):
    username = f"{role[:4]}_{uuid.uuid4().hex[:6]}"
    body = {"username": username, "password": "12345678", "role": role, **extra}
    res = client.post("/api/auth/signup", json=body)
    assert res.status_code == 200, res.text
    data = res.json()
    return data, {"Authorization": "Bearer " + data["accessToken"]}


def test_health(client):
    assert client.get("/health").status_code == 200


def test_requires_auth(client):
    assert client.get("/api/auth/me").status_code in (401, 403)


def test_instructor_student_flow(client):
    inst, inst_h = _signup(client, "instructor", name="강사A")

    mat = client.post(
        "/api/materials",
        headers=inst_h,
        data={"subjectId": "subject-1", "title": "테스트 강의자료"},
        files={"file": ("note.txt", b"hello world")},
    )
    assert mat.status_code == 201, mat.text

    post = client.post(
        "/api/community/posts",
        headers=inst_h,
        json={"subjectId": "subject-1", "title": "공지", "content": "수업 공지입니다."},
    )
    assert post.status_code == 201, post.text
    reply = client.post(
        f"/api/community/posts/{post.json()['id']}/replies",
        headers=inst_h,
        json={"content": "확인했습니다."},
    )
    assert reply.status_code == 201, reply.text

    stu, stu_h = _signup(
        client, "student", name="학생A", email=f"{uuid.uuid4().hex[:6]}@test.local", grade="고1"
    )
    link = client.post(
        "/api/auth/link-instructor", headers=stu_h, json={"instructorCode": inst["instructorCode"]}
    )
    assert link.status_code == 200, link.text

    boot = client.get("/api/bootstrap", headers=stu_h)
    assert boot.status_code == 200
    assert len(boot.json()["materials"]) >= 1

    sub = client.post(
        "/api/submissions",
        headers=stu_h,
        json={
            "id": "sub-" + uuid.uuid4().hex[:6],
            "studentId": stu["studentId"],
            "assignmentId": "assign-1",
            "score": 88,
            "submittedAt": "2026-04-13",
            "answerText": "답안입니다.",
        },
    )
    assert sub.status_code == 201, sub.text

    graded = client.put(
        f"/api/submissions/{sub.json()['id']}", headers=inst_h, json={"score": 90, "feedback": "좋습니다."}
    )
    assert graded.status_code == 200, graded.text
    assert graded.json()["score"] == 90
    assert graded.json()["feedback"] == "좋습니다."


def test_ai_recommendation_uses_assignment_titles(client, monkeypatch):
    """AI 추천 프롬프트에 DB의 과제 제목과 점수가 들어가는지 확인 (Ollama 호출은 대체)."""
    captured = {}

    def fake_recommendation(**kwargs):
        captured.update(kwargs)
        return "약점 단원을 복습하세요."

    import app.main as main_module

    monkeypatch.setattr(main_module, "get_ai_recommendation", fake_recommendation)

    inst, inst_h = _signup(client, "instructor", name="강사B")
    stu, stu_h = _signup(
        client, "student", name="학생B", email=f"{uuid.uuid4().hex[:6]}@test.local", grade="고2"
    )
    client.post(
        "/api/auth/link-instructor", headers=stu_h, json={"instructorCode": inst["instructorCode"]}
    ).raise_for_status()

    assignment = client.get("/api/assignments", headers=inst_h).json()[0]
    client.post(
        "/api/submissions",
        headers=stu_h,
        json={
            "id": "sub-" + uuid.uuid4().hex[:6],
            "studentId": stu["studentId"],
            "assignmentId": assignment["id"],
            "score": 55,
            "submittedAt": "2026-04-14",
            "answerText": "답안",
        },
    ).raise_for_status()

    res = client.post("/api/ai-recommendation", headers=inst_h, json={"studentId": stu["studentId"]})
    assert res.status_code == 200, res.text
    assert res.json()["recommendation"] == "약점 단원을 복습하세요."
    assert captured["recent_submissions"][0] == {"title": assignment["title"], "score": 55}
