import { useMemo, useState } from 'react'

import type { DocumentSummary } from '../../api/documents'
import Modal from '../../components/Modal'

const RECOMMEND_COUNT = 3
const MIN_SCORE = 0.35

// 파일명 비교용: 확장자·버전 표기(v2, ver1.3)·최종/final·기호·공백을 빼고 NFC 소문자로 맞춘다
function nameKey(name: string) {
  return name
    .normalize('NFC')
    .toLowerCase()
    .replace(/\.[a-z0-9]+$/, '')
    .replace(/(ver|v)\s?\d+(\.\d+)*/g, '')
    .replace(/최종|수정본|사본|final|copy/g, '')
    .replace(/[^\p{L}\p{N}]/gu, '')
}

function bigrams(text: string) {
  const grams = new Map<string, number>()
  for (let i = 0; i < text.length - 1; i++) {
    const gram = text.slice(i, i + 2)
    grams.set(gram, (grams.get(gram) ?? 0) + 1)
  }
  return grams
}

// 0~1. 같은 이름 1, 한쪽이 다른 쪽을 포함하면 0.9, 그 외는 글자쌍 겹침(Dice)
function nameSimilarity(a: string, b: string) {
  const x = nameKey(a)
  const y = nameKey(b)
  if (!x || !y) return 0
  if (x === y) return 1
  if (x.length >= 2 && y.length >= 2 && (x.includes(y) || y.includes(x))) return 0.9
  const gx = bigrams(x)
  const gy = bigrams(y)
  let overlap = 0
  for (const [gram, count] of gx) overlap += Math.min(count, gy.get(gram) ?? 0)
  const total = Math.max(1, x.length - 1 + (y.length - 1))
  return (2 * overlap) / total
}

const searchKey = (text: string) => text.normalize('NFC').toLowerCase().replace(/\s+/g, '')

function DocumentRow({
  doc,
  selected,
  hint,
  onSelect,
}: {
  doc: DocumentSummary
  selected: boolean
  hint?: string
  onSelect: () => void
}) {
  return (
    <button
      type="button"
      onClick={onSelect}
      disabled={doc.pending}
      title={doc.pending ? '승인 대기 중인 버전이 있어 새 버전을 올릴 수 없습니다' : undefined}
      className={`flex w-full cursor-pointer items-center gap-3 rounded-md border px-3 py-2.5 text-left transition disabled:cursor-not-allowed disabled:opacity-45 ${selected ? 'border-primary-500/60 bg-primary-500/[0.06]' : 'border-background-600/70 hover:border-background-500'}`}
    >
      <span className="min-w-0 flex-1">
        <span className="flex items-center gap-1.5">
          <span className="truncate text-body text-foreground-100">{doc.name}</span>
          {hint && (
            <span className="shrink-0 rounded-sm border border-primary-500/40 px-1 text-caption text-primary-300">
              {hint}
            </span>
          )}
        </span>
        <span className="mt-0.5 block truncate text-caption text-foreground-500">
          {doc.team} · HEAD v{doc.version} · {doc.updatedAt}
        </span>
      </span>
      {doc.pending ? (
        <span className="shrink-0 text-caption text-amber-300">승인 대기</span>
      ) : selected ? (
        <i className="ri-check-line shrink-0 text-subtitle text-primary-300" aria-hidden />
      ) : null}
    </button>
  )
}

function DocumentSearchModal({
  documents,
  selectedId,
  onSelect,
  onClose,
}: {
  documents: DocumentSummary[]
  selectedId: string | undefined
  onSelect: (id: string) => void
  onClose: () => void
}) {
  const [query, setQuery] = useState('')
  const [team, setTeam] = useState<string | null>(null)
  const teams = useMemo(() => [...new Set(documents.map((d) => d.team))].sort(), [documents])

  const key = searchKey(query)
  const results = documents
    .filter((d) => team == null || d.team === team)
    .filter((d) => !key || searchKey(d.name).includes(key) || searchKey(d.team).includes(key))
    .sort((a, b) => b.updatedAtTime - a.updatedAtTime)

  return (
    <Modal title="기준 문서 찾기" onClose={onClose} width="max-w-2xl">
      <label className="flex h-10 items-center gap-2 rounded-md border border-background-600/80 bg-background-950/40 px-3 focus-within:border-primary-500/60">
        <i className="ri-search-line text-body text-foreground-500" aria-hidden />
        <span className="sr-only">문서 이름 검색</span>
        <input
          autoFocus
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="문서 이름이나 팀으로 검색"
          className="min-w-0 flex-1 bg-transparent text-body text-foreground-100 outline-none placeholder:text-foreground-600"
        />
      </label>

      {teams.length > 1 && (
        <div className="mt-3 flex flex-wrap gap-1.5" role="group" aria-label="팀 필터">
          {[null, ...teams].map((name) => (
            <button
              key={name ?? 'all'}
              type="button"
              aria-pressed={team === name}
              onClick={() => setTeam(name)}
              className={`cursor-pointer rounded-full border px-2.5 py-1 text-caption transition ${team === name ? 'border-primary-500/60 bg-primary-500/10 text-primary-200' : 'border-background-600/80 text-foreground-400 hover:text-foreground-200'}`}
            >
              {name ?? '전체'}
            </button>
          ))}
        </div>
      )}

      <p className="mt-3 text-caption text-foreground-500">
        {results.length}개 · 최근 수정순 · 승인 대기 중인 문서는 고를 수 없습니다
      </p>
      <div className="mt-2 max-h-[55vh] space-y-1.5 overflow-y-auto pr-1">
        {results.length === 0 ? (
          <p className="py-8 text-center text-small text-foreground-500">
            찾는 문서가 없습니다. 새 문서로 등록하려면 창을 닫고 '새 문서로 등록'을 고르세요.
          </p>
        ) : (
          results.map((doc) => (
            <DocumentRow
              key={doc.id}
              doc={doc}
              selected={doc.id === selectedId}
              onSelect={() => {
                onSelect(doc.id)
                onClose()
              }}
            />
          ))
        )}
      </div>
    </Modal>
  )
}

interface DocumentPickerProps {
  documents: DocumentSummary[] // 새 버전을 올릴 수 있는 문서
  selected: DocumentSummary | undefined
  fileName: string | undefined
  onSelect: (id: string) => void
}

// 기준 문서 선택: 올린 파일명과 비슷한 문서 3개를 먼저 보여 주고, 나머지는 검색 창에서 고른다
function DocumentPicker({ documents, selected, fileName, onSelect }: DocumentPickerProps) {
  const [searching, setSearching] = useState(false)

  const scored = fileName
    ? documents
        .map((doc) => ({ doc, score: nameSimilarity(doc.name, fileName) }))
        .filter((item) => item.score >= MIN_SCORE)
        .sort((a, b) => b.score - a.score || b.doc.updatedAtTime - a.doc.updatedAtTime)
    : []
  const byName = scored.length > 0
  const recommended = byName
    ? scored.slice(0, RECOMMEND_COUNT)
    : [...documents]
        .sort((a, b) => b.updatedAtTime - a.updatedAtTime)
        .slice(0, RECOMMEND_COUNT)
        .map((doc) => ({ doc, score: 0 }))

  return (
    <div className="mt-3">
      {selected ? (
        <div className="flex flex-wrap items-center gap-2">
          <div className="min-w-0 flex-1">
            <DocumentRow doc={selected} selected onSelect={() => setSearching(true)} />
          </div>
          <button
            type="button"
            onClick={() => setSearching(true)}
            className="flex h-9 shrink-0 cursor-pointer items-center gap-1.5 rounded-md border border-background-600/80 px-3 text-small text-foreground-300 transition hover:border-primary-500/50 hover:text-primary-200"
          >
            <i className="ri-search-line text-body" aria-hidden /> 다른 문서 찾기
          </button>
        </div>
      ) : (
        <>
          <p className="mb-1.5 text-caption text-foreground-500">
            {byName ? '파일명과 비슷한 문서' : '최근 수정한 문서'}
          </p>
          <div className="space-y-1.5">
            {recommended.map(({ doc, score }) => (
              <DocumentRow
                key={doc.id}
                doc={doc}
                selected={false}
                hint={score === 1 ? '같은 이름' : undefined}
                onSelect={() => onSelect(doc.id)}
              />
            ))}
          </div>
          <button
            type="button"
            onClick={() => setSearching(true)}
            className="mt-2 flex cursor-pointer items-center gap-1 text-small text-primary-300 hover:text-primary-200"
          >
            <i className="ri-search-line" aria-hidden /> 전체 {documents.length}개에서 찾기
          </button>
        </>
      )}

      {searching && (
        <DocumentSearchModal
          documents={documents}
          selectedId={selected?.id}
          onSelect={onSelect}
          onClose={() => setSearching(false)}
        />
      )}
    </div>
  )
}

export default DocumentPicker
