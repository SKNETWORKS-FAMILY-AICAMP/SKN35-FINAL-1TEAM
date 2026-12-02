import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'

import { errorMessage } from '../api/client'
import { changeRequestQueries, createChangeRequest } from '../api/documents'
import Modal from './Modal'
import SelectBox from './SelectBox'

const MESSAGE_MAX = 500
const WHOLE_DOCUMENT = ''

interface ChangeRequestDialogProps {
  docId: string
  docName: string
  // 관련 문단 후보 (변경 보기의 바뀐 문단 요약). 없으면 문서 전체로 보낸다
  paragraphs: string[]
  onClose: () => void
  onSent: () => void
}

// 알림을 받은 팀이 문서 작성자에게 수정을 요청한다. 마지막 제출자와 그 팀 PL 에게 알림이 간다
function ChangeRequestDialog({ docId, docName, paragraphs, onClose, onSent }: ChangeRequestDialogProps) {
  const queryClient = useQueryClient()
  const [paragraph, setParagraph] = useState(WHOLE_DOCUMENT)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  const send = useMutation({
    mutationFn: () => createChangeRequest(docId, paragraph || null, message.trim()),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: changeRequestQueries.ofDocument(docId).queryKey })
      onSent()
    },
    onError: (err) => setError(errorMessage(err, '변경 요청을 보내지 못했습니다.')),
  })

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!message.trim()) {
      setError('요청 내용을 입력해 주세요.')
      return
    }
    setError('')
    send.mutate()
  }

  return (
    <Modal title="변경 요청" onClose={onClose}>
      <form onSubmit={handleSubmit} className="space-y-3" noValidate>
        <p className="text-small leading-relaxed text-foreground-400">
          <span className="text-foreground-100">{docName}</span>의 마지막 제출자와 그 팀 PL에게
          알림이 갑니다. 요청을 보내도 원본 문서는 바뀌지 않습니다.
        </p>
        {paragraphs.length > 0 && (
          <label className="block">
            <span className="mb-1.5 block text-small text-foreground-500">관련 문단</span>
            <SelectBox value={paragraph} onChange={(e) => setParagraph(e.target.value)}>
              <option value={WHOLE_DOCUMENT}>문서 전체</option>
              {paragraphs.map((label) => (
                <option key={label} value={label}>
                  {label}
                </option>
              ))}
            </SelectBox>
          </label>
        )}
        <label className="block">
          <span className="mb-1.5 block text-small text-foreground-500">요청 내용</span>
          <textarea
            value={message}
            onChange={(e) => setMessage(e.target.value)}
            maxLength={MESSAGE_MAX}
            rows={4}
            autoFocus
            placeholder="무엇을 고쳐야 하는지 간단히 적어 주세요."
            className="w-full resize-none rounded-md border border-background-600/70 bg-background-800/50 px-3 py-2 text-body leading-relaxed text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60"
          />
          <span className="mt-1 block text-right text-caption text-foreground-600">
            {message.length} / {MESSAGE_MAX}
          </span>
        </label>
        {error && (
          <p role="alert" className="text-small text-red-300">
            {error}
          </p>
        )}
        <div className="flex gap-2">
          <button
            type="submit"
            disabled={send.isPending}
            className="h-9 flex-1 cursor-pointer whitespace-nowrap rounded-md bg-primary-500 text-body font-semibold text-background-950 transition hover:bg-primary-400 disabled:cursor-default disabled:opacity-60"
          >
            {send.isPending ? '보내는 중…' : '변경 요청 보내기'}
          </button>
          <button
            type="button"
            onClick={onClose}
            className="h-9 flex-1 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 text-body text-foreground-300 transition hover:bg-background-800/60"
          >
            취소
          </button>
        </div>
      </form>
    </Modal>
  )
}

export default ChangeRequestDialog
