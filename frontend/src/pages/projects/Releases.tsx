import { useState } from 'react'
import { Button, Input, Popconfirm, Segmented, Spin, Switch, message } from 'antd'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { projectApi } from '../../api/client'
import type { ForgeKind, ReleaseTarget } from '../../api/types'
import { TrashIcon } from '../../components/ui/icons'
import { getErrorDetail } from '../../utils/errors'

const KINDS: Record<ForgeKind, { label: string; placeholder: string; token: string }> = {
  github: {
    label: 'GitHub',
    placeholder: 'https://github.com/owner/name',
    token: 'A fine-grained token for this one repository, with Contents: Read and write.',
  },
  gitea: {
    label: 'Gitea / Forgejo',
    placeholder: 'https://gitea.example.com/owner/name',
    token: 'An access token with the repository scope set to Read and Write.',
  },
}

/**
 * The repository whose releases get this project's builds. Saves on its own: this
 * tab is not part of the settings form, and the token is never sent back here.
 */
export default function Releases({ projectId, canEdit }: { projectId: number; canEdit: boolean }) {
  const { data: target, isPending, isError } = useQuery({
    queryKey: ['releaseTarget', projectId], queryFn: () => projectApi.releaseTarget(projectId),
  })
  return (
    <div className="flex flex-col gap-4">
      <p className="m-0 text-sm" style={{ color: 'var(--ink-muted)' }}>
        A passed build can be published to a release of one repository: the download, its SHA-256 and the SBOM. Files
        a release already has are never replaced. Changes here are saved with the button below, apart from the other tabs.
      </p>
      {isPending ? <Spin />
        : isError ? <p className="m-0 text-sm text-alert-400">Could not load where this project publishes.</p>
        : canEdit ? <TargetForm key={target?.updated_at ?? 'new'} projectId={projectId} target={target} />
        : <ReadOnly target={target} />}
    </div>
  )
}

function ReadOnly({ target }: { target: ReleaseTarget | null }) {
  return (
    <section className="glass-card p-4 text-sm" style={{ color: 'var(--ink-muted)' }}>
      {target ? (
        <>
          <div className="break-all" style={{ color: 'var(--ink)' }}>{target.url}</div>
          <div className="mt-1">
            {target.on_tag ? 'Builds of a tag are published when they pass.' : 'Builds are published by hand.'}{' '}
            {target.draft ? 'New releases stay drafts.' : 'New releases are public at once.'}
          </div>
        </>
      ) : 'This project publishes nowhere yet.'}
      <p className="m-0 mt-2" style={{ color: 'var(--ink-faint)' }}>Only the project's creator or a project manager can change this.</p>
    </section>
  )
}

function TargetForm({ projectId, target }: { projectId: number; target: ReleaseTarget | null }) {
  const queryClient = useQueryClient()
  const [kind, setKind] = useState<ForgeKind>(target?.kind ?? 'github')
  const [url, setUrl] = useState(target?.url ?? '')
  const [token, setToken] = useState('')
  const [onTag, setOnTag] = useState(target?.on_tag ?? true)
  const [draft, setDraft] = useState(target?.draft ?? true)
  const failed = (fallback: string) => (err: unknown) => message.error(getErrorDetail(err, fallback))
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['releaseTarget', projectId] })

  const check = useMutation({
    mutationFn: () => projectApi.checkReleaseTarget(projectId),
    onSuccess: (r) => {
      if (r.ok) message.success('The token reaches the repository.')
      else message.error(r.error ?? 'The check failed.')
    },
    onError: failed('Could not check the repository'),
  })
  const save = useMutation({
    mutationFn: () => projectApi.setReleaseTarget(projectId, { kind, url, ...(token ? { token } : {}), on_tag: onTag, draft }),
    onSuccess: () => { check.mutate(); return refresh() },
    onError: failed('Could not save where to publish'),
  })
  const remove = useMutation({
    mutationFn: () => projectApi.removeReleaseTarget(projectId),
    onSuccess: refresh,
    onError: failed('Could not remove the repository'),
  })
  const changed = !target || !!token || kind !== target.kind || url !== target.url || onTag !== target.on_tag || draft !== target.draft

  return (
    <section className="glass-card p-4" aria-label="Release repository">
      <Segmented<ForgeKind> value={kind} onChange={setKind} aria-label="Service"
        options={(Object.keys(KINDS) as ForgeKind[]).map((k) => ({ value: k, label: KINDS[k].label }))} />
      <label className="block mt-4 text-sm" style={{ color: 'var(--ink-muted)' }}>
        Repository
        <Input className="input-field mt-1" value={url} placeholder={KINDS[kind].placeholder} onChange={(e) => setUrl(e.target.value)} />
      </label>
      <label className="block mt-4 text-sm" style={{ color: 'var(--ink-muted)' }}>
        Token
        <Input.Password className="input-field mt-1" value={token} autoComplete="new-password"
          placeholder={target ? `Stored${target.token_hint ? ` (…${target.token_hint})` : ''}; enter a new one to replace it` : ''}
          onChange={(e) => setToken(e.target.value)} />
      </label>
      <p className="m-0 mt-1 text-[13px]" style={{ color: 'var(--ink-faint)' }}>
        {KINDS[kind].token} Stored encrypted, used for this project only.
      </p>
      <div className="flex flex-col gap-3 mt-4 text-sm" style={{ color: 'var(--ink-muted)' }}>
        <label className="flex items-start gap-2">
          <Switch size="small" className="mt-0.5" checked={onTag} onChange={setOnTag} aria-label="Publish builds of a tag" />
          <span>Publish builds of a tag when they pass. Any other passed build can be published from its page.</span>
        </label>
        <label className="flex items-start gap-2">
          <Switch size="small" className="mt-0.5" checked={draft} onChange={setDraft} aria-label="Create releases as drafts" />
          <span>Create releases as drafts, for someone to publish. Off: public as soon as every file is uploaded.</span>
        </label>
      </div>
      <div className="flex flex-wrap gap-2 mt-4">
        <Button type="primary" disabled={!changed || !url.trim() || (!target && !token)} loading={save.isPending} onClick={() => save.mutate()}>
          Save
        </Button>
        {target && (
          <>
            <Button disabled={changed} loading={check.isPending} onClick={() => check.mutate()}>Check access</Button>
            <Popconfirm title="Stop publishing this project's builds?" description="The stored token is deleted. Releases stay as they are."
              okText="Remove" onConfirm={() => remove.mutate()}>
              <Button danger icon={<TrashIcon />} loading={remove.isPending}>Remove</Button>
            </Popconfirm>
          </>
        )}
      </div>
    </section>
  )
}
