# test_chat.py
import os, requests
from dotenv import load_dotenv
load_dotenv()

endpoint = os.environ["AZURE_OPENAI_ENDPOINT"]
key = os.environ["AZURE_OPENAI_API_KEY"]
deployment = "gpt-4o"  # 1단계에서 만든 이름

url = f"{endpoint}/openai/deployments/{deployment}/chat/completions?api-version=2024-08-01-preview"
headers = {"api-key": key, "content-type": "application/json"}
payload = {
  "messages": [{"role":"user","content":"한 문장으로 자기소개 해줘."}],
  "temperature": 0.2
}

r = requests.post(url, headers=headers, json=payload, timeout=30)
print(r.status_code, r.text[:500])
