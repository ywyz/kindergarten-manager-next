import type {
  ConfirmRequestBody,
  Context,
  OperationResult,
  SaveRequestBody,
  Snapshot,
  Week,
  WeekTarget,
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
  login(code: string): Promise<ApiResult<Context>>
  getSession(): Promise<ApiResult<Context>>
  logout(csrf: string): Promise<ApiResult<void>>
  selectClass(csrf: string, classId: string): Promise<ApiResult<Context>>
  getWeek(csrf: string, target: WeekTarget): Promise<ApiResult<Week>>
  saveWeek(csrf: string, target: WeekTarget, body: SaveRequestBody): Promise<ApiResult<Week>>
  confirmWeek(csrf: string, target: WeekTarget, body: ConfirmRequestBody): Promise<ApiResult<Snapshot>>
  getConfirmation(csrf: string, target: WeekTarget, confirmationId: string): Promise<ApiResult<Snapshot>>
  getOperation(csrf: string, target: WeekTarget, requestId: string): Promise<ApiResult<OperationResult>>
}
