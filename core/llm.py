
import ollama
from ollama import ResponseError


class CandyLLM:
    def __init__(self, model: str = "qwen2.5:3b"):
        self.model = model
        self.client = ollama.Client(host="http://localhost:11434")

    def generate_response(self, prompt: str) -> str:
        try:
            response = self.client.chat(
                model=self.model,
                messages=[
                    {
                        "role": "user",
                        "content": prompt
                    }
                ]
            )

            return response["message"]["content"]

        except ResponseError as error:
            return f"Model error: {error}"

        except Exception as error:
            return f"Connection error: {error}"
