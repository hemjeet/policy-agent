import json
import os
import random
import threading
import time
import uuid
import requests
from locust import HttpUser, task, between, tag
from locust.exception import StopUser

SEED_PHONES = [
    "+91-9876543210",
    "+91-9876543211",
    "+91-9876543212",
    "+91-9876543213",
    "+91-9876543214",
]

KB_QUERIES = [
    "How do I file a health insurance claim?",
    "What is No Claim Bonus?",
    "Is my health insurance premium tax deductible?",
    "What documents do I need for a motor claim?",
    "How do I port my health insurance?",
    "What is not covered under health insurance?",
]

TRANSACTIONAL_QUERY_TEMPLATES = [
    "What is the status of my claims?",
    "Show me my active policies.",
    "What is the status of my claims? My registered phone number is {phone}.",
    "Do I have any pending claims for {phone}?",
]

# Shared JWT cache across simulated users so /auth/send-otp (5/min limit) is called at most once per seed phone.
_TOKEN_CACHE: dict[str, str] = {}
_TOKEN_LOCK = threading.Lock()
_USER_COUNTER = 0


class PolicyAgentUser(HttpUser):
    wait_time = between(1, 3)

    def on_start(self):
        self.thread_id = str(uuid.uuid4())
        self.client.headers.update({"Content-Type": "application/json"})
        self.phone = self._pick_phone()
        token = self._authenticate(self.phone)
        self.client.headers.update({"Authorization": f"Bearer {token}"})
        self._stream_session = requests.Session()
        self._stream_session.headers.update({
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        })

    def on_stop(self):
        if hasattr(self, "_stream_session"):
            self._stream_session.close()

    def _pick_phone(self) -> str:
        global _USER_COUNTER
        with _TOKEN_LOCK:
            phone = SEED_PHONES[_USER_COUNTER % len(SEED_PHONES)]
            _USER_COUNTER += 1
        return phone

    def _authenticate(self, phone: str) -> str:
        env_token = os.getenv("LOCUST_AUTH_TOKEN", "").strip()
        if env_token:
            return env_token

        with _TOKEN_LOCK:
            if phone in _TOKEN_CACHE:
                return _TOKEN_CACHE[phone]

            otp_resp = self.client.post(
                "/auth/send-otp",
                name="/auth/send-otp",
                json={"phone": phone},
            )
            if otp_resp.status_code != 200:
                raise StopUser(f"OTP request failed ({otp_resp.status_code}): {otp_resp.text[:200]}")

            demo_otp = otp_resp.json().get("demo_otp")
            if not demo_otp:
                raise StopUser(
                    "demo_otp missing from /auth/send-otp response. "
                    "Set LOCUST_AUTH_TOKEN when testing against production."
                )

            verify_resp = self.client.post(
                "/auth/verify-otp",
                name="/auth/verify-otp",
                json={"phone": phone, "otp": demo_otp},
            )
            if verify_resp.status_code != 200:
                raise StopUser(f"OTP verify failed ({verify_resp.status_code}): {verify_resp.text[:200]}")

            token = verify_resp.json()["access_token"]
            _TOKEN_CACHE[phone] = token
            return token

    def _new_thread(self):
        self.thread_id = str(uuid.uuid4())

    def _post_chat(self, query: str, name: str):
        self._new_thread()
        payload = {"message": query, "thread_id": self.thread_id}

        with self.client.post("/chat", name=name, json=payload, catch_response=True) as resp:
            if resp.status_code != 200:
                resp.failure(f"HTTP {resp.status_code}: {resp.text[:200]}")
                return
            try:
                data = resp.json()
            except ValueError:
                resp.failure("Invalid JSON response")
                return
            if "error" in data:
                resp.failure(f"API Error: {data['error']}")
            elif not data.get("response"):
                resp.failure("Empty response field")

    @tag("chat", "knowledge")
    @task(3)
    def ask_kb_question(self):
        self._post_chat(random.choice(KB_QUERIES), "/chat (KB)")

    @tag("chat", "transactional")
    @task(1)
    def ask_transactional_question(self):
        query = random.choice(TRANSACTIONAL_QUERY_TEMPLATES).format(phone=self.phone)
        self._post_chat(query, "/chat (Transactional)")

    def _fire_stream_metric(self, name: str, response_time_ms: float, response_length: int = 0, exception=None):
        self.environment.events.request.fire(
            request_type="POST",
            name=name,
            response_time=response_time_ms,
            response_length=response_length,
            exception=exception,
            context=self.context(),
        )

    @tag("stream", "knowledge")
    @task(2)
    def stream_kb_question(self):
        self._new_thread()
        query = random.choice(KB_QUERIES)
        payload = {"message": query, "thread_id": self.thread_id}
        base_url = (self.host or self.environment.host or "").rstrip("/")
        name = "/chat/stream (KB)"

        start = time.perf_counter()
        try:
            with self._stream_session.post(
                f"{base_url}/chat/stream",
                json=payload,
                stream=True,
                timeout=120,
            ) as resp:
                if resp.status_code != 200:
                    elapsed_ms = (time.perf_counter() - start) * 1000
                    self._fire_stream_metric(
                        name,
                        elapsed_ms,
                        exception=Exception(f"HTTP {resp.status_code}: {resp.text[:200]}"),
                    )
                    return

                chunk_count = 0
                total_bytes = 0
                stream_error = None
                for line in resp.iter_lines(decode_unicode=True):
                    if not line:
                        continue
                    total_bytes += len(line.encode("utf-8"))
                    if not line.startswith("data: "):
                        continue
                    data_str = line[6:]
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if "error" in chunk:
                        stream_error = Exception(f"Stream Error: {chunk['error']}")
                        break
                    if chunk.get("content"):
                        chunk_count += 1

                elapsed_ms = (time.perf_counter() - start) * 1000
                if stream_error is not None:
                    self._fire_stream_metric(name, elapsed_ms, total_bytes, exception=stream_error)
                elif chunk_count == 0:
                    self._fire_stream_metric(
                        name,
                        elapsed_ms,
                        total_bytes,
                        exception=Exception("No content chunks received"),
                    )
                else:
                    self._fire_stream_metric(name, elapsed_ms, total_bytes)
        except Exception as e:
            elapsed_ms = (time.perf_counter() - start) * 1000
            self._fire_stream_metric(name, elapsed_ms, exception=e)
