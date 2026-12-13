"""Person request and response schemas."""

from datetime import date
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

OperationalStatus = Literal[
	"보류", "편성 가능", "편성 완료", "연기", "고발대상자", "학생예비군",
	"동원미지정", "동원지정 대상 아님", "0년차", "9년차 이상", "비활성", "휴가 중", "국외 체류",
	"연차 미등록", "연차 확인 필요", "직책 미등록", "동원 상태 미등록", "동원 상태 확인 필요",
	"동원 구분 미등록", "동원 구분 확인 필요",
	"등록 상태 확인 필요", "편성 확인 필요",
]

class PersonMobilizationFields(BaseModel):
	callup_unit: str | None = Field(default=None, max_length=100)
	assembly_time: str | None = Field(default=None, max_length=100)
	response_time: str | None = Field(default=None, max_length=100)
	address: str | None = Field(default=None, max_length=255)

	@field_validator("callup_unit", "assembly_time", "response_time", "address", mode="before")
	@classmethod
	def empty_to_none(cls, value):
		if isinstance(value, str):
			return value.strip() or None
		return value


class PersonBase(PersonMobilizationFields):
	name: str
	branch: str
	rank: str | None = None
	unit: str | None = None
	specialty: str | None = None
	origin_type: str | None = None
	registration_type: str | None = None
	service_year: int = Field(ge=0, le=99)
	discharge_date: date | None = None
	callup_release_date: date | None = None
	position: str
	mobilization_status: str = "해당없음"
	status: str = "active"
	squad_id: int | None = None

	# Inputs must declare a designation for 동원 연차; read schemas render stored data
	# as-is so people with 동원 구분 미등록 appear in lists with that blocker instead
	# of breaking the response.
	_require_mobilization: ClassVar[bool] = True

	@model_validator(mode="after")
	def validate_training_category(self) -> "PersonBase":
		if type(self)._require_mobilization and 1 <= self.service_year <= 4 \
				and self.mobilization_status not in {
			"지정",
			"동원지정",
			"미지정",
			"동원미지정",
			"학생",
			"학생예비군",
			"보류",
			"일부보류",
			"훈련일부보류",
			"designated",
			"non_designated",
			"student",
			"partial_hold",
		}:
			raise ValueError("1-4 year reservists require a mobilization status")
		return self

class PersonCreate(PersonBase):
	military_number: str
	previous_training_hours: int | None = Field(
		default=None,
		description="이전 부대 이수 훈련 시간 (null이면 신규, > 0 이면 예비군 전입)",
	)

class PersonUpdate(PersonMobilizationFields):
	name: str | None = None
	branch: str | None = None
	rank: str | None = None
	unit: str | None = None
	specialty: str | None = None
	origin_type: str | None = None
	service_year: int | None = Field(default=None, ge=0, le=99)
	discharge_date: date | None = None
	callup_release_date: date | None = None
	position: str | None = None
	mobilization_status: str | None = None
	status: str | None = None
	squad_id: int | None = None

class PersonProfileUpdate(PersonMobilizationFields):
	model_config = ConfigDict(extra="forbid")
	military_number: str
	name: str
	unit: str
	branch: str
	status: str
	mobilization_status: str
	position: str
	specialty: str
	discharge_date: date | None = None
	callup_release_date: date | None = None

class PersonRead(PersonBase):
	model_config = ConfigDict(from_attributes=True)

	_require_mobilization: ClassVar[bool] = False

	military_number: str
	service_year: int | None = None
	position: str | None = None
	mobilization_status: str | None = None
	operational_statuses: list[OperationalStatus] = Field(default_factory=list)

	@model_validator(mode="after")
	def validate_training_category(self) -> "PersonRead":
		# Stored incomplete records are readable; status badges explain missing facts.
		return self


class TrainingHoursSummary(BaseModel):
	required_hours: int
	counted_hours: int
	credited_hours: int
	recognized_hours: int
	carryover_hours: int
	unmet_required_hours: int
	remaining_hours: int
	training_status: str
	needs_review_reason: str | None = None
	latest_round: int | None = None
	latest_status: str | None = None
	latest_schedule_id: int | None = None
	over_limit: bool = False
	is_incomplete: bool = False


class PersonRosterRead(PersonRead):
	specialty_name: str | None = None
	specialty_category: str | None = None
	training_hours_summary: TrainingHoursSummary | None = None
	formation_category: str | None = None
	formation_category_label: str | None = None
	squad_category: str | None = None
	squad_category_label: str | None = None
	training_type: str | None = None
