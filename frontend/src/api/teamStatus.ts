import { isRecord, isStringArray } from './client'

export interface SentTeamStatusResponse {
  team_id: number
  team_name: string
  recipient_count: number // 0 이면 알림 받을 팀원이 없다
  responded_count: number
  need_work_count: number
  responders: string[]
}

export function isSentTeamStatus(value: unknown): value is SentTeamStatusResponse {
  return isRecord(value) && typeof value.team_id === 'number' && typeof value.team_name === 'string' &&
    typeof value.recipient_count === 'number' && typeof value.responded_count === 'number' &&
    typeof value.need_work_count === 'number' && isStringArray(value.responders)
}

export function sentTeamState(team: SentTeamStatusResponse): 'none' | 'done' | 'pending' {
  return team.recipient_count === 0 ? 'none' : team.responded_count > 0 ? 'done' : 'pending'
}
