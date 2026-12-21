import type {
  ConfirmRequestBody,
  OperationResult,
  SaveRequestBody,
  SessionInfo,
  Snapshot,
  TeacherKey,
  Week,
} from './types.ts'

export interface HttpApiError {
  kind: 'http'
  status: number
  message: string
}

export interface UnknownApiError {
  kind: 'unknown'
  reason: 'network' | 'timeout' | 'server' | 'malformed'
  message: string
}

export type ApiError = HttpApiError | UnknownApiError
export type ApiResult<T> = { ok: true; data: T } | { ok: false; error: ApiError }

export interface WebApi {
  createSession(teacher: TeacherKey): Promise<ApiResult<SessionInfo>>
  deleteSession(token: string): Promise<ApiResult<void>>
  getWeek(token: string): Promise<ApiResult<Week>>
  saveWeek(token: string, body: SaveRequestBody): Promise<ApiResult<Week>>
  confirmWeek(token: string, body: ConfirmRequestBody): Promise<ApiResult<Snapshot>>
  getConfirmation(token: string, confirmationId: string): Promise<ApiResult<Snapshot>>
  getOperation(token: string, requestId: string): Promise<ApiResult<OperationResult>>
}
