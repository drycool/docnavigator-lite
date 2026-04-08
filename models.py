from typing import Optional

from sqlmodel import Field, SQLModel


class CodeEntry(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    code: str = Field(index=True)
    filename: str = Field(index=True)
    node_number: str = Field(index=True)
