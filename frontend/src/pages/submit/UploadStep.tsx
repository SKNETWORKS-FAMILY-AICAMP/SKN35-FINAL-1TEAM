import { useState, type DragEvent } from 'react'
import { Link } from 'react-router'

import {
  SCOPE_DESC,
  formatFileSize,
  SCOPE_OPTIONS,
  type DocumentSummary,
  type DuplicateDocument,
  type Scope,
} from '../../api/documents'
import type { Approver } from '../../api/project'
import type { ApprovalMode, SubmissionMode } from '../../api/submissions'
import SelectBox from '../../components/SelectBox'
import DocumentPicker from './DocumentPicker'

const ACCEPTED_EXTENSIONS = ['pdf', 'docx', 'pptx', 'hwp', 'hwpx', 'xlsx', 'md', 'txt']
// 서버 상한과 같다 (backend file_guard.MAX_FILE_SIZE, nginx client_max_body_size)
const MAX_FILE_MB = 50
const PROJECT_DOC_PREVIEW = 4

const EXT_ICON: Record<string, string> = {
  docx: 'ri-file-word-2-line',
  pptx: 'ri-slideshow-line',
  xlsx: 'ri-table-line',
  pdf: 'ri-file-pdf-2-line',
  md: 'ri-markdown-line',
}

const CHECKLIST = [
  '새 버전은 문서 소유 팀만 올릴 수 있습니다 (PM은 모든 문서).',
  '같은 문서에 승인 요청이 있으면 새로 제출할 수 없습니다.',
  'AI가 영향 있다고 본 팀은 기본으로 알림 대상에 들어갑니다.',
  '변경된 기준의 적용 시점을 함께 적어두세요.',
]

function getExtension(name: string) {
  return name.split('.').pop()?.toLowerCase() ?? ''
}

// 올린 파일과 이름이 같은 다른 팀 문서 (확장자·버전 표기 제외). 소유 팀만 새 버전을 올릴 수 있어 누구에게 요청할지 알린다
export interface OtherTeamMatch {
  doc: DocumentSummary
  contactRole: 'PL' | 'PM' // 팀 문서면 그 팀 PL, 팀 없는 PM 문서면 PM
  contacts: string[]
}

interface UploadStepProps {
  file: File | null
  mode: SubmissionMode
  projectDocuments: DocumentSummary[]
  baseDocuments: DocumentSummary[] // 새 버전을 올릴 수 있는 문서 (PM 은 전체, 그 외는 내 팀)
  ownTeamOnly: boolean // PM 이 아니면 내 팀 문서만 기준 문서로 고를 수 있다
  otherTeamMatch: OtherTeamMatch | undefined
  documentsState: 'loading' | 'error' | 'ready' // 문서 목록 상태. 받기 전에는 제출하지 않는다
  onRetryDocuments: () => void
  sameFileDocs: DuplicateDocument[] // 올린 파일과 바이트가 같은 기존 문서
  nameDuplicate: DuplicateDocument | undefined // 새 문서 자리에서 이름이 같은 문서
  selectedDoc: DocumentSummary | undefined
  approvers: Approver[]
  approverId: number | null
  approvalMode: ApprovalMode
  uploading: boolean // 파일을 고르자마자 올리는 중
  uploaded: boolean // 가드레일 통과, upload_id 받음
  uploadError: string // 가드레일에 걸린 사유 (파일은 내려 둔다)
  failure: string // 분석 실패로 돌아왔을 때의 사유 (AI 지시로 보이는 문장 등)
  submitting: boolean
  error: string
  onFileChange: (file: File | null) => void
  onModeChange: (mode: SubmissionMode) => void
  onDocumentChange: (documentId: string) => void
  onApproverChange: (projectMemberId: number) => void
  scope: Scope
  previousScope: Scope | undefined // 기존 문서의 지금 공개 범위 (새 문서면 없음)
  teamScopeAllowed: boolean
  onScopeChange: (scope: Scope) => void
  onStart: () => void
}

// 선택 컨트롤 공통 규칙: 라디오는 왼쪽, 선택되면 강조색 테두리 + 옅은 강조색 배경.
// 강조색은 '고른 것'에만 쓰고 안내 상자에는 쓰지 않는다
const SELECTED_SURFACE = 'border-primary-500/60 bg-primary-500/[0.07]'

function RadioDot({ selected }: { selected: boolean }) {
  return (
    <span
      className={`flex h-4 w-4 shrink-0 items-center justify-center rounded-full border ${selected ? 'border-primary-400' : 'border-background-500'}`}
      aria-hidden
    >
      {selected && <span className="h-2 w-2 rounded-full bg-primary-400" />}
    </span>
  )
}

function ModeOption({
  selected,
  disabled = false,
  title,
  desc,
  onClick,
}: {
  selected: boolean
  disabled?: boolean
  title: string
  desc: string
  onClick: () => void
}) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={selected}
      onClick={onClick}
      disabled={disabled}
      className={`flex cursor-pointer items-start gap-3 rounded-md border px-3.5 py-3 text-left transition disabled:cursor-not-allowed disabled:opacity-40 ${selected ? SELECTED_SURFACE : 'border-background-600/70 hover:border-background-500'}`}
    >
      <span className="mt-1">
        <RadioDot selected={selected} />
      </span>
      <span className="min-w-0">
        <span
          className={`block text-lead ${selected ? 'font-medium text-foreground-50' : 'text-foreground-100'}`}
        >
          {title}
        </span>
        <span className="mt-1 block text-caption text-foreground-500">{desc}</span>
      </span>
    </button>
  )
}

// 공개 범위는 좁은 범위 → 넓은 범위 순서라 세로 목록으로 둔다 (아래로 갈수록 넓어진다).
// 목록 폭(@container)이 넓으면 설명을 라벨 옆에, 좁으면 아래에 둔다 (화면 폭이 아니라 왼쪽 칸 폭 기준)
function ScopeOption({
  scope,
  selected,
  current,
  blockedReason,
  onClick,
}: {
  scope: Scope
  selected: boolean
  current: boolean // 기존 문서의 지금 범위
  blockedReason: string // 고를 수 없는 사유 (고를 수 있으면 빈 값)
  onClick: () => void
}) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={selected}
      onClick={onClick}
      disabled={blockedReason !== ''}
      className={`flex min-h-11 w-full cursor-pointer items-center gap-3 rounded-md border px-3 py-2 text-left transition disabled:cursor-not-allowed disabled:opacity-45 ${selected ? SELECTED_SURFACE : 'border-transparent hover:bg-background-800/50'}`}
    >
      <RadioDot selected={selected} />
      <span className="flex min-w-0 flex-1 flex-col gap-0.5 @md:flex-row @md:items-center @md:gap-4">
        <span
          className={`flex shrink-0 items-center gap-1.5 whitespace-nowrap text-body @md:w-44 ${selected ? 'font-medium text-foreground-50' : 'text-foreground-200'}`}
        >
          {scope}
          {current && (
            <span className="rounded-sm border border-background-500/80 px-1 text-caption font-normal text-foreground-400">
              지금 범위
            </span>
          )}
        </span>
        <span className="text-caption text-foreground-500">
          {blockedReason || SCOPE_DESC[scope]}
        </span>
      </span>
    </button>
  )
}

function UploadStep({
  file,
  mode,
  projectDocuments,
  baseDocuments,
  ownTeamOnly,
  otherTeamMatch,
  documentsState,
  onRetryDocuments,
  sameFileDocs,
  nameDuplicate,
  selectedDoc,
  approvers,
  approverId,
  approvalMode,
  uploading,
  uploaded,
  uploadError,
  failure,
  submitting,
  error,
  onFileChange,
  onModeChange,
  onDocumentChange,
  onApproverChange,
  scope,
  previousScope,
  teamScopeAllowed,
  onScopeChange,
  onStart,
}: UploadStepProps) {
  const [dragging, setDragging] = useState(false)
  const [fileError, setFileError] = useState('')
  // 새 문서로 올리려는 파일과 이름이 같은 문서가 있으면 알린다. 막지는 않고, 새 버전으로 올릴지 사용자가 고른다
  const duplicateDoc = mode === 'new' && file ? nameDuplicate : undefined
  // '새 버전으로 올리기'는 승인된 HEAD 가 있고 내가 고를 수 있는 문서일 때만
  const duplicateTarget = duplicateDoc
    ? baseDocuments.find((d) => d.documentId === duplicateDoc.document_id)
    : undefined
  const docScope = ownTeamOnly ? '내 팀' : '프로젝트'

  const selectFile = (next: File | undefined) => {
    if (!next || submitting) return
    if (!ACCEPTED_EXTENSIONS.includes(getExtension(next.name))) {
      setFileError('지원하지 않는 형식입니다. 텍스트를 추출할 수 있는 파일만 올릴 수 있습니다.')
      return
    }
    if (next.size > MAX_FILE_MB * 1024 * 1024) {
      setFileError(
        `파일이 너무 큽니다 (${formatFileSize(next.size)}). 최대 ${MAX_FILE_MB}MB까지 올릴 수 있습니다.`,
      )
      return
    }
    setFileError('')
    onFileChange(next)
  }

  const handleDrop = (e: DragEvent) => {
    e.preventDefault()
    setDragging(false)
    selectFile(e.dataTransfer.files?.[0])
  }

  const ext = file ? getExtension(file.name) : ''

  return (
    <fieldset disabled={submitting} className="min-w-0 grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_330px]">
      <section className="panel p-4 md:p-5">
        {failure && (
          <div
            role="alert"
            className="mb-4 flex items-start gap-2.5 rounded-md border border-red-500/30 bg-red-500/[0.07] px-3.5 py-3"
          >
            <i className="ri-error-warning-line mt-0.5 text-subtitle text-red-300" />
            <div className="min-w-0">
              <p className="text-lead font-medium text-red-200">분석하지 못했습니다</p>
              <p className="mt-0.5 text-small leading-relaxed text-red-200/90">{failure}</p>
              <p className="mt-1 text-caption text-foreground-400">
                파일을 고친 뒤 다시 올려 주세요. 문서·승인자 선택은 그대로 남아 있습니다.
              </p>
            </div>
          </div>
        )}

        {file ? (
          <div className="flex items-center gap-3 rounded-lg border border-background-600/70 bg-background-800/40 px-4 py-5 md:px-5">
            <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-md border border-background-600/70 bg-background-900/60 text-title text-primary-300">
              <i className={EXT_ICON[ext] ?? 'ri-file-text-line'} aria-hidden />
            </span>
            <div className="min-w-0 flex-1">
              <p className="truncate text-subtitle text-foreground-100">{file.name}</p>
              <p className="mt-0.5 flex flex-wrap items-center gap-x-2 text-small text-foreground-500">
                <span className="whitespace-nowrap">
                  {ext.toUpperCase()} · {formatFileSize(file.size)}
                </span>
                {uploaded ? (
                  <span className="inline-flex items-center gap-1 whitespace-nowrap text-accent-400">
                    <i className="ri-checkbox-circle-line" aria-hidden /> 업로드 완료
                  </span>
                ) : uploading ? (
                  <span className="inline-flex items-center gap-1 whitespace-nowrap text-primary-300">
                    <i className="ri-loader-4-line animate-spin" aria-hidden /> 올리는 중
                  </span>
                ) : null}
              </p>
            </div>
            <button
              type="button"
              onClick={() => onFileChange(null)}
              className="flex h-9 shrink-0 cursor-pointer items-center gap-1.5 rounded-md border border-background-600/80 px-3 text-small text-foreground-300 transition hover:border-red-400/60 hover:text-red-300"
            >
              <i className="ri-delete-bin-line text-body" aria-hidden /> 삭제
            </button>
          </div>
        ) : (
          <div
            onDragOver={(e) => {
              e.preventDefault()
              setDragging(true)
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={handleDrop}
            className={`flex flex-col items-center justify-center gap-3 rounded-lg border border-dashed px-6 py-12 text-center transition ${dragging ? 'border-primary-500' : 'border-background-500/80 bg-background-900/40 hover:border-primary-500/50'}`}
          >
            <span className="flex h-12 w-12 items-center justify-center rounded-full border border-background-600 bg-background-800/70 text-primary-300">
              <i className="ri-upload-cloud-2-line text-xl" />
            </span>
            <div>
              <p className="text-subtitle text-foreground-100">파일을 끌어다 놓거나 선택하세요</p>
              <p className="mt-1 text-small text-foreground-500">
                {ACCEPTED_EXTENSIONS.map((e) => e.toUpperCase()).join(' · ')} (텍스트 추출 가능한
                파일, 1개, 최대 {MAX_FILE_MB}MB)
              </p>
            </div>
            <label className="mt-1 flex h-9 cursor-pointer items-center gap-1.5 rounded-md border border-background-600/80 px-3 text-small text-foreground-200 transition hover:border-primary-500/50 hover:text-primary-200">
              <i className="ri-folder-open-line text-body" /> 파일 선택
              <input
                type="file"
                accept={ACCEPTED_EXTENSIONS.map((e) => `.${e}`).join(',')}
                className="hidden"
                onChange={(e) => {
                  selectFile(e.target.files?.[0])
                  e.target.value = ''
                }}
              />
            </label>
          </div>
        )}

        {(fileError || uploadError) && (
          <p className="mt-3 flex items-start gap-1.5 text-small leading-relaxed text-red-300">
            <i className="ri-error-warning-line mt-0.5 text-body" />
            {fileError || `올릴 수 없는 파일입니다. ${uploadError}`}
          </p>
        )}

        {sameFileDocs.length > 0 && (
          <div
            role="alert"
            className="mt-3 flex items-start gap-2 rounded-md border border-amber-400/30 bg-amber-400/10 px-3 py-2.5 text-caption leading-relaxed text-amber-200"
          >
            <i className="ri-file-copy-2-line mt-px text-body text-amber-400" aria-hidden />
            <span>
              이미 등록된 문서와 같은 파일입니다:{' '}
              {sameFileDocs
                .map(
                  (d) =>
                    `'${d.name}' (${d.team} · ${d.version_number != null ? `HEAD v${d.version_number}` : '첫 승인 대기 중'})`,
                )
                .join(', ')}
              . 고친 파일을 올린 게 맞는지 확인하세요.
            </span>
          </div>
        )}

        {otherTeamMatch && (
          // 하려던 일(이 문서의 새 버전)을 할 수 없다는 안내라 같은 이름·같은 파일과 같은 경고 단계로 둔다
          <div
            role="note"
            className="mt-3 flex items-start gap-2 rounded-md border border-amber-400/30 bg-amber-400/10 px-3 py-2.5 text-caption leading-relaxed text-amber-200"
          >
            <i className="ri-error-warning-line mt-px text-body text-amber-400" aria-hidden />
            <span>
              <span className="block font-semibold text-amber-100">
                다른 팀 문서와 이름이 같습니다
              </span>
              {otherTeamMatch.doc.team} 문서 '{otherTeamMatch.doc.name}'는 소유 팀만 새 버전을 올릴
              수 있습니다. 수정이 필요하면{' '}
              {otherTeamMatch.contacts.length > 0 ? (
                <>
                  {otherTeamMatch.contactRole === 'PM' ? 'PM' : `${otherTeamMatch.doc.team} PL`}{' '}
                  <strong className="font-semibold text-amber-100">
                    {otherTeamMatch.contacts.join(', ')}
                  </strong>
                  에게
                </>
              ) : otherTeamMatch.contactRole === 'PM' ? (
                'PM에게'
              ) : (
                `${otherTeamMatch.doc.team}에`
              )}{' '}
              요청하세요. 다른 문서라면 새 문서로 등록하면 됩니다.
            </span>
          </div>
        )}

        <div className="mt-5">
          {/* <p className="text-caption uppercase tracking-[0.18em] text-foreground-600">문서 연결</p> */}
          <div
            role="radiogroup"
            aria-label="문서 연결"
            className="mt-2.5 grid grid-cols-1 gap-2 sm:grid-cols-2"
          >
            <ModeOption
              selected={mode === 'existing'}
              disabled={documentsState === 'ready' && baseDocuments.length === 0}
              title="기존 문서의 새 버전"
              // 새 문서 모드에서는 selectedDoc 이 비어 있다. '문서 없음'은 고를 수 있는 문서 개수로만 판단한다
              desc={
                documentsState === 'loading'
                  ? '문서 목록을 불러오는 중'
                  : documentsState === 'error'
                    ? '문서 목록을 불러오지 못했습니다'
                    : baseDocuments.length === 0
                      ? `${docScope} 문서가 아직 없습니다`
                      : selectedDoc
                        ? `${selectedDoc.name} · HEAD v${selectedDoc.version} → v${selectedDoc.version + 1}`
                        : `${docScope} 문서 ${baseDocuments.length}개 중 선택`
              }
              onClick={() => onModeChange('existing')}
            />
            <ModeOption
              selected={mode === 'new'}
              title="새 문서로 등록"
              desc="문서명은 파일명으로 자동 입력"
              onClick={() => onModeChange('new')}
            />
          </div>

          {documentsState === 'loading' ? (
            <p className="mt-3 flex items-center gap-1.5 text-caption text-foreground-500">
              <i className="ri-loader-4-line animate-spin text-body" aria-hidden />
              문서 목록을 불러오는 중입니다. 목록을 받은 뒤 제출할 수 있습니다.
            </p>
          ) : documentsState === 'error' ? (
            <p className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1 text-caption text-red-300">
              <i className="ri-error-warning-line text-body" aria-hidden />
              문서 목록을 불러오지 못해 기존 문서 여부를 확인할 수 없습니다.
              <button
                type="button"
                onClick={onRetryDocuments}
                className="cursor-pointer text-primary-300 underline-offset-2 hover:text-primary-200 hover:underline"
              >
                다시 불러오기
              </button>
            </p>
          ) : mode === 'existing' ? (
            <>
              <DocumentPicker
                documents={baseDocuments}
                selected={selectedDoc}
                fileName={file?.name}
                onSelect={onDocumentChange}
              />
              {selectedDoc && (
                <p className="mt-2 flex items-center gap-1.5 text-caption text-foreground-500">
                  <i className="ri-information-line text-body text-primary-400" />
                  기준 버전은 HEAD v{selectedDoc.version}로 자동 기록됩니다.
                </p>
              )}
              {selectedDoc?.pending && (
                <p className="mt-2 flex items-center gap-1.5 text-caption text-amber-300">
                  <i className="ri-error-warning-line text-body" />이 문서에 승인 대기 중인 버전이
                  있어 새 버전을 올릴 수 없습니다. 다른 문서를 고르세요.
                </p>
              )}
            </>
          ) : duplicateDoc ? (
            <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-2 rounded-md border border-amber-400/30 bg-amber-400/10 px-3 py-2.5 text-caption leading-relaxed text-amber-200">
              <span className="flex flex-1 items-start gap-1.5">
                <i className="ri-error-warning-line mt-px text-body text-amber-400" />
                {duplicateDoc.version_number == null ? (
                  <span>
                    이름이 같은 새 문서 '{duplicateDoc.name}'({duplicateDoc.team})가 첫 승인을
                    기다리고 있습니다. 같은 문서라면 승인된 뒤 새 버전으로 올리세요. 다른 문서라면
                    그대로 새 문서로 등록해도 됩니다.
                  </span>
                ) : (
                  <span>
                    같은 이름의 문서가 있습니다 ('{duplicateDoc.name}' · {duplicateDoc.team} · HEAD
                    v{duplicateDoc.version_number}). 같은 문서를 고친 파일이면 새 버전으로 올려야
                    변경이 추적됩니다. 다른 문서라면 그대로 새 문서로 등록해도 됩니다.
                  </span>
                )}
              </span>
              {duplicateTarget && (
                <button
                  type="button"
                  disabled={duplicateTarget.pending}
                  title={duplicateTarget.pending ? '이 문서는 승인 대기 중입니다' : undefined}
                  onClick={() => {
                    onDocumentChange(duplicateTarget.id)
                    onModeChange('existing')
                  }}
                  className="cursor-pointer whitespace-nowrap rounded-md border border-amber-400/40 px-2.5 py-1 font-medium text-amber-100 transition hover:bg-amber-400/15 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {duplicateTarget.pending ? '승인 대기 중' : '새 버전으로 올리기'}
                </button>
              )}
            </div>
          ) : (
            <p className="mt-3 flex items-center gap-1.5 text-caption leading-relaxed text-foreground-500">
              <i className="ri-information-line text-body text-primary-400" />새 문서는 파일명으로
              등록됩니다. 문서명을 따로 입력하지 않아도 됩니다.
            </p>
          )}
        </div>

        <div className="mt-6 border-t border-background-700/70 pt-6">
          <p className="text-subtitle font-semibold text-foreground-50">공개 범위</p>
          <div role="radiogroup" aria-label="공개 범위" className="@container mt-2 space-y-1">
            {SCOPE_OPTIONS.map((option) => (
              <ScopeOption
                key={option}
                scope={option}
                selected={scope === option}
                current={option === previousScope}
                blockedReason={
                  option === '팀 내부' && !teamScopeAllowed
                    ? '팀이 없는 PM 문서는 쓸 수 없습니다'
                    : ''
                }
                onClick={() => onScopeChange(option)}
              />
            ))}
          </div>
          {((previousScope &&
            SCOPE_OPTIONS.indexOf(scope) > SCOPE_OPTIONS.indexOf(previousScope)) ||
            scope === '외부 공유') && (
            <p className="mt-2 flex items-start gap-1.5 text-caption leading-relaxed text-amber-300">
              <i className="ri-error-warning-line mt-px text-body" />
              {previousScope && SCOPE_OPTIONS.indexOf(scope) > SCOPE_OPTIONS.indexOf(previousScope)
                ? `공개 범위가 넓어집니다 (${previousScope} → ${scope}). 승인되면 더 많은 사람이 이 문서를 보고 검색할 수 있습니다.`
                : '초대된 외부 게스트까지 열람·검색합니다. 개인정보는 가려지지만 내용을 한 번 더 확인하세요.'}
            </p>
          )}
        </div>

        <div className="mt-6 border-t border-background-700/70 pt-6">
          <p className="text-subtitle font-semibold text-foreground-50">승인자</p>
          {approvalMode === 'self' ? (
            <p className="mt-2.5 flex items-center gap-2 rounded-md border border-background-600/70 bg-background-800/40 px-3 py-2.5 text-body text-foreground-200 sm:max-w-[calc(50%-4px)]">
              <i className="ri-shield-user-line text-subtitle" /> 본인 승인
            </p>
          ) : approvalMode === 'skip' ? (
            <p className="mt-2.5 flex items-center gap-2 rounded-md border border-background-600/70 bg-background-800/40 px-3 py-2.5 text-body text-foreground-200 sm:max-w-[calc(50%-4px)]">
              <i className="ri-skip-forward-line text-subtitle" /> 승인 생략 문서
            </p>
          ) : approvers.length > 0 ? (
            <label className="mt-2.5 block sm:max-w-[calc(50%-4px)]">
              <span className="sr-only">승인자 선택</span>
              <SelectBox
                value={approverId ?? ''}
                onChange={(e) => onApproverChange(Number(e.target.value))}
              >
                {approvers.map((m) => (
                  <option key={m.project_member_id} value={m.project_member_id}>
                    {m.name} · {m.is_pm ? 'PM' : 'PL'}
                  </option>
                ))}
              </SelectBox>
            </label>
          ) : (
            <p className="mt-2.5 flex items-center gap-1.5 text-caption text-red-300">
              <i className="ri-error-warning-line text-body" />
              지정할 수 있는 승인자가 없습니다. 프로젝트 설정에서 승인권자를 추가해 주세요.
            </p>
          )}
          <p className="mt-2 flex items-center gap-1.5 text-caption text-foreground-500">
            <i className="ri-information-line text-body text-primary-400" />
            {approvalMode === 'self'
              ? 'PM·PL은 자기 문서를 바로 승인합니다. 화면과 감사 로그에 "자기 승인"으로 남습니다.'
              : approvalMode === 'skip'
                ? '이 문서는 승인 없이 바로 HEAD에 반영됩니다. 영향 팀 알림은 똑같이 갑니다.'
                : 'PM과 내 팀 PL 중 1명을 고릅니다. 제출 뒤에도 승인권자를 바꿀 수 있습니다.'}
          </p>
        </div>

        <div className="mt-5 flex flex-wrap items-center gap-2 border-t border-background-700/60 pt-4">
          {error ? (
            <p className="flex items-center gap-1 text-caption text-red-300">
              <i className="ri-error-warning-line" /> 분석을 시작하지 못했습니다. {error}
            </p>
          ) : (
            <p className="flex items-center gap-1 text-caption text-foreground-600">
              <i className="ri-info-card-line" /> 병합 셀·수식이 많은 XLSX는 추출 정확도가 낮을 수
              있습니다.
            </p>
          )}
          <button
            type="button"
            disabled={
              !uploaded ||
              (approvalMode === 'approver' && !approverId) ||
              submitting ||
              documentsState !== 'ready' ||
              (mode === 'existing' && (!selectedDoc || selectedDoc.pending))
            }
            onClick={onStart}
            className="ml-auto flex h-9 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md bg-foreground-50 px-4 text-body font-medium text-background-950 transition hover:bg-foreground-100 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {submitting ? '시작하는 중' : uploading ? '파일 올리는 중' : '분석 시작'}{' '}
            <i className="ri-arrow-right-line text-body" />
          </button>
        </div>
      </section>

      <aside className="space-y-3">
        <div className="panel p-4">
          <h2 className="text-subtitle font-semibold text-foreground-50">제출 전 확인</h2>
          <ul className="mt-3 space-y-2 text-small leading-relaxed text-foreground-400">
            {CHECKLIST.map((item) => (
              <li key={item} className="flex gap-2">
                <i className="ri-check-line mt-0.5 text-primary-400" />
                {item}
              </li>
            ))}
          </ul>
        </div>

        <div className="panel p-4">
          <h2 className="text-subtitle font-semibold text-foreground-50">이 프로젝트의 문서</h2>
          <ul className="mt-2 divide-y divide-background-700/60">
            {projectDocuments.slice(0, PROJECT_DOC_PREVIEW).map((doc) => (
              <li key={doc.id} className="flex items-center justify-between gap-2 py-2">
                <span className="min-w-0 truncate text-small text-foreground-300">{doc.name}</span>
                <span className="flex shrink-0 items-center gap-1 text-caption text-foreground-500">
                  v{doc.version}
                  {doc.pending && <span className="h-1.5 w-1.5 rounded-full bg-red-400" />}
                </span>
              </li>
            ))}
          </ul>
          <Link
            to="/documents"
            className="mt-2 flex cursor-pointer items-center gap-1 text-small text-primary-300 hover:text-primary-200"
          >
            전체 보기 <i className="ri-arrow-right-line" />
          </Link>
        </div>
      </aside>
    </fieldset>
  )
}

export default UploadStep
