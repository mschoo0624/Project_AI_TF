from pydantic import BaseModel, Field


class AssignmentSelection(BaseModel):
    person_id: str
    squad_id: int


class AssignmentConfirmation(BaseModel):
    assignments: list[AssignmentSelection] = Field(min_length=1)
    # 고발 검토 대상은 편성을 막지 않지만, 수동 편성 시 사용자가 경고를 확인해야 한다.
    review_acknowledged: bool = False
