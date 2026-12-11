import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'

import { errorMessage } from '../../api/client'
import {
  COMPANY_USERS_KEY,
  downloadUserImportTemplate,
  importUsers,
  organizationQueries,
  USER_LEVEL_LABEL,
  previewUserImport,
  type UserImportPreview,
} from '../../api/organizations'

const TEMPLATE_FILENAME = '직원_등록_양식.xlsx'

interface EmployeeImportProps {
  onNotify: (message: string) => void
}

// 양식 다운로드 → 엑셀 업로드(미리보기) → 정상 행만 등록. 등록된 직원에게는 비밀번호 설정 메일이 간다
function EmployeeImport({ onNotify }: EmployeeImportProps) {
  const queryClient = useQueryClient()
  const fileInput = useRef<HTMLInputElement>(null)
  const [file, setFile] = useState<File | null>(null)
  const [preview, setPreview] = useState<UserImportPreview | null>(null)
  const [error, setError] = useState('')

  const reset = () => {
    setFile(null)
    setPreview(null)
    if (fileInput.current) fileInput.current.value = ''
  }

  const templateMutation = useMutation({
    mutationFn: downloadUserImportTemplate,
    onSuccess: (blob) => {
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = TEMPLATE_FILENAME
      link.click()
      URL.revokeObjectURL(url)
    },
    onError: (err) => setError(errorMessage(err, '양식을 내려받지 못했습니다.')),
  })

  const previewMutation = useMutation({
    mutationFn: previewUserImport,
    onSuccess: setPreview,
    onError: (err) => {
      reset()
      setError(errorMessage(err, '파일을 확인하지 못했습니다. 잠시 후 다시 시도해 주세요.'))
    },
  })

  const importMutation = useMutation({
    mutationFn: importUsers,
    onSuccess: ({ created_count }) => {
      queryClient.invalidateQueries({ queryKey: COMPANY_USERS_KEY })
      queryClient.invalidateQueries({ queryKey: organizationQueries.departments().queryKey })
      reset()
      onNotify(`직원 ${created_count}명을 등록하고 비밀번호 설정 메일을 보냈습니다.`)
    },
    onError: (err) =>
      setError(errorMessage(err, '직원을 등록하지 못했습니다. 잠시 후 다시 시도해 주세요.')),
  })

  const handleFile = (selected: File | undefined) => {
    if (!selected) return
    setError('')
    setPreview(null)
    setFile(selected)
    previewMutation.mutate(selected)
  }

  // 오류 행을 위로 올려 먼저 보이게 한다
  const rows = preview
    ? [...preview.rows].sort((a, b) => Number(b.errors.length > 0) - Number(a.errors.length > 0))
    : []

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={templateMutation.isPending}
          onClick={() => {
            setError('')
            templateMutation.mutate()
          }}
          className="flex h-8 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md border border-background-600/80 px-3 text-small text-foreground-300 transition hover:bg-background-800/60 disabled:cursor-default disabled:opacity-60"
        >
          <i className="ri-download-2-line" /> 양식 다운로드
        </button>
        <button
          type="button"
          disabled={previewMutation.isPending || importMutation.isPending}
          onClick={() => fileInput.current?.click()}
          className="flex h-8 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md bg-foreground-50 px-3 text-small font-medium text-background-950 transition hover:bg-foreground-100 disabled:cursor-default disabled:opacity-40"
        >
          <i className="ri-upload-2-line" />
          {previewMutation.isPending ? '확인 중…' : '엑셀 업로드'}
        </button>
        <input
          ref={fileInput}
          type="file"
          accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
          hidden
          onChange={(e) => handleFile(e.target.files?.[0])}
        />
        {file && <span className="truncate text-small text-foreground-500">{file.name}</span>}
      </div>

      {error && (
        <p className="whitespace-pre-line rounded-md border border-red-400/30 bg-red-400/10 px-3 py-2 text-small text-red-200">
          {error}
        </p>
      )}

      {preview && file && (
        <div className="space-y-3 rounded-md border border-background-700/70 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-small text-foreground-300">
              정상 <span className="text-foreground-50">{preview.valid_count}명</span>
              {preview.error_count > 0 && (
                <>
                  {' · '}오류 <span className="text-red-300">{preview.error_count}명</span>
                  <span className="ml-1.5 text-foreground-500">(오류 행은 등록하지 않습니다)</span>
                </>
              )}
            </p>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={reset}
                className="h-8 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 px-3 text-small text-foreground-300 transition hover:bg-background-800/60"
              >
                취소
              </button>
              <button
                type="button"
                disabled={preview.valid_count === 0 || importMutation.isPending}
                onClick={() => {
                  setError('')
                  importMutation.mutate(file)
                }}
                className="h-8 cursor-pointer whitespace-nowrap rounded-md bg-foreground-50 px-4 text-small font-medium text-background-950 transition hover:bg-foreground-100 disabled:cursor-default disabled:opacity-40"
              >
                {importMutation.isPending ? '등록 중…' : `${preview.valid_count}명 등록`}
              </button>
            </div>
          </div>

          <div className="max-h-80 overflow-auto rounded-md border border-background-700/70">
            <table className="w-full min-w-[640px] text-left">
              <thead className="sticky top-0 bg-background-900">
                <tr className="border-b border-background-700/70 text-caption text-foreground-500">
                  <th className="w-14 px-3 py-2 font-normal">행</th>
                  <th className="px-3 py-2 font-normal">이름</th>
                  <th className="px-3 py-2 font-normal">이메일</th>
                  <th className="px-3 py-2 font-normal">부서</th>
                  <th className="w-16 px-3 py-2 font-normal">권한</th>
                  <th className="px-3 py-2 font-normal">결과</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-background-700/60 text-small">
                {rows.map((row) => (
                  <tr
                    key={row.row_number}
                    className={row.errors.length ? 'bg-red-400/5' : undefined}
                  >
                    <td className="px-3 py-2 text-foreground-500">{row.row_number}</td>
                    <td className="px-3 py-2 text-foreground-100">{row.name}</td>
                    <td className="truncate px-3 py-2 text-foreground-400">{row.email}</td>
                    <td className="px-3 py-2 text-foreground-300">{row.dept_name}</td>
                    <td className="px-3 py-2 text-foreground-300">
                      {row.user_type ? USER_LEVEL_LABEL[row.user_type] : '-'}
                    </td>
                    <td className="px-3 py-2">
                      {row.errors.length ? (
                        <span className="whitespace-pre-line text-red-300">
                          {row.errors.join('\n')}
                        </span>
                      ) : (
                        <span className="text-emerald-300">등록 가능</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}

export default EmployeeImport
