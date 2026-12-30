import hashlib

from pydantic import BaseModel, Field, computed_field


class CodeChunk(BaseModel):
    file_path: str
    name: str
    type: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    content: str = Field(min_length=1)

    @computed_field
    @property
    def chunk_id(self) -> str:
        raw = (
            f"{self.file_path}:"
            f"{self.start_line}:"
            f"{self.end_line}:"
            f"{self.content}"
        )

        return hashlib.sha256(
            raw.encode("utf-8")
        ).hexdigest()