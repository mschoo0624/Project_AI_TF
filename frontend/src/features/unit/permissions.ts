// 부대관리 화면 권한. 기존 auth의 role(approver=동대장, scheduler=상근예비역, viewer=감사실)을 따릅니다.
// 화면에서 버튼을 숨기는 용도일 뿐이므로, 백엔드를 연결할 때 서버에서도 같은 검사가 필요합니다.
import { readAuth } from '../training/auth'
import type { AuthUser } from '../training/auth'

export type UnitPermissions = {
  schedule: boolean
  inspectionCheck: boolean
  findingCreate: boolean
  findingEdit: boolean
  equipment: boolean
  formUpload: boolean
}

const NONE: UnitPermissions = { schedule: false, inspectionCheck: false, findingCreate: false, findingEdit: false, equipment: false, formUpload: false }

const BY_ROLE: Record<AuthUser['role'], UnitPermissions> = {
  approver: { schedule: true, inspectionCheck: true, findingCreate: true, findingEdit: true, equipment: true, formUpload: true },
  scheduler: { ...NONE, schedule: true, inspectionCheck: true, equipment: true },
  viewer: { ...NONE, findingCreate: true },
}

export function unitPermissions(): UnitPermissions {
  const role = readAuth()?.user.role
  return (role && BY_ROLE[role]) || NONE
}

export const currentUserName = () => readAuth()?.user.username ?? ''
