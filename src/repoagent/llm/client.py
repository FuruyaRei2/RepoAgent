from openai import OpenAI
from openai.types.chat import ChatCompletionMessage

from repoagent.core.config import settings


class LLMClient:
    def __init__(self):
        self.client = OpenAI(
            api_key=settings.llm_api_key.get_secret_value(),
            base_url=settings.llm_base_url,
            timeout=30,
            max_retries=1,
        )

        self.model = settings.llm_model

        self.prompt_tokens = 0
        self.completion_tokens = 0

    def _record_usage(self, response):
        if response.usage:
            self.prompt_tokens += response.usage.prompt_tokens
            self.completion_tokens += response.usage.completion_tokens

    def chat(self, messages: list[dict]) -> str:
        response = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
        )

        self._record_usage(response)

        return response.choices[0].message.content or ""

    def chat_with_tools(
        self,
        messages: list[dict],
        tools: list[dict],
    ) -> ChatCompletionMessage:

        response = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            tools=tools,
            tool_choice="auto",
        )

        self._record_usage(response)

        return response.choices[0].message

    def get_usage(self) -> dict:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": (
                self.prompt_tokens + self.completion_tokens
            ),
        }


if __name__ == "__main__":
    llm = LLMClient()

    messages = [
        {
            "role": "system",
            "content": "你是一名专业的Python代码分析助手。",
        },
        {
            "role": "user",
            "content": "请用一句话解释什么是AST。",
        },
    ]

    answer = llm.chat(messages)

    print("模型回答：")
    print(answer)

    print("\nToken消耗：")
    print(llm.get_usage())