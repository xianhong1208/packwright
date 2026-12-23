import { useState } from 'react'
import { Button, Input, Popconfirm, Spin, Switch, message } from 'antd'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { projectApi } from '../../api/client'
import type { ImageTarget } from '../../api/types'
import { TrashIcon } from '../../components/ui/icons'
import { getErrorDetail } from '../../utils/errors'

/**
 * The registry this project's Docker images are pushed to. Saves on its own: this
 * tab is not part of the settings form, and the token is never sent back here.
 */
export default function ImageRegistry({ projectId, canEdit }: { projectId: number; canEdit: boolean }) {
  const { data: target, isPending, isError } = useQuery({
    queryKey: ['imageTarget', projectId], queryFn: () => projectApi.imageTarget(projectId),
  })
  return (
    <div className="flex flex-col gap-4">
      <p className="m-0 text-sm" style={{ color: 'var(--ink-muted)' }}>
        A passed build that makes a Docker image can push it to a registry, tagged with its version. A version the
        registry already has is never replaced. Changes here are saved with the button below, apart from the other tabs.
      </p>
      {isPending ? <Spin />
        : isError ? <p className="m-0 text-sm text-alert-400">Could not load where this project pushes its images.</p>
        : canEdit ? <TargetForm key={target?.updated_at ?? 'new'} projectId={projectId} target={target} />
        : <ReadOnly target={target} />}
    </div>
  )
}

function ReadOnly({ target }: { target: ImageTarget | null }) {
  return (
    <section className="glass-card p-4 text-sm" style={{ color: 'var(--ink-muted)' }}>
      {target ? (
        <>
          <div className="break-all" style={{ color: 'var(--ink)' }}>{target.image}</div>
          <div className="mt-1">
            {target.on_tag ? 'Images of tag builds are pushed when they pass.' : 'Images are pushed by hand.'}
            {target.latest && ' The newest release is also tagged latest.'}
          </div>
        </>
      ) : 'This project pushes its images nowhere yet.'}
      <p className="m-0 mt-2" style={{ color: 'var(--ink-faint)' }}>Only the project's creator or a project manager can change this.</p>
    </section>
  )
}

function TargetForm({ projectId, target }: { projectId: number; target: ImageTarget | null }) {
  const queryClient = useQueryClient()
  const [image, setImage] = useState(target?.image ?? '')
  const [username, setUsername] = useState(target?.username ?? '')
  const [token, setToken] = useState('')
  const [onTag, setOnTag] = useState(target?.on_tag ?? true)
  const [latest, setLatest] = useState(target?.latest ?? false)
  const failed = (fallback: string) => (err: unknown) => message.error(getErrorDetail(err, fallback))
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['imageTarget', projectId] })

  const check = useMutation({
    mutationFn: () => projectApi.checkImageTarget(projectId),
    onSuccess: (r) => {
      if (r.ok) message.success('The token can push to the registry.')
      else message.error(r.error ?? 'The check failed.')
    },
    onError: failed('Could not check the registry'),
  })
  const save = useMutation({
    mutationFn: () => projectApi.setImageTarget(projectId, { image, username, ...(token ? { token } : {}), on_tag: onTag, latest }),
    onSuccess: () => { check.mutate(); return refresh() },
    onError: failed('Could not save the registry'),
  })
  const remove = useMutation({
    mutationFn: () => projectApi.removeImageTarget(projectId),
    onSuccess: refresh,
    onError: failed('Could not remove the registry'),
  })
  const changed = !target || !!token || image !== target.image || username !== target.username
    || onTag !== target.on_tag || latest !== target.latest

  return (
    <section className="glass-card p-4" aria-label="Image registry">
      <label className="block text-sm" style={{ color: 'var(--ink-muted)' }}>
        Image
        <Input className="input-field mt-1" value={image} placeholder="registry.example.com/team/app" onChange={(e) => setImage(e.target.value)} />
      </label>
      <p className="m-0 mt-1 text-[13px]" style={{ color: 'var(--ink-faint)' }}>
        Without a tag. Docker Hub: owner/name. GitHub: ghcr.io/owner/name. Put http:// in front for a registry without TLS.
      </p>
      <label className="block mt-4 text-sm" style={{ color: 'var(--ink-muted)' }}>
        User name
        <Input className="input-field mt-1" value={username} autoComplete="off" onChange={(e) => setUsername(e.target.value)} />
      </label>
      <label className="block mt-4 text-sm" style={{ color: 'var(--ink-muted)' }}>
        Token
        <Input.Password className="input-field mt-1" value={token} autoComplete="new-password"
          placeholder={target ? `Stored${target.token_hint ? ` (…${target.token_hint})` : ''}; enter a new one to replace it` : ''}
          onChange={(e) => setToken(e.target.value)} />
      </label>
      <p className="m-0 mt-1 text-[13px]" style={{ color: 'var(--ink-faint)' }}>
        An access token that may push packages, not your password. Stored encrypted, used for this project only.
      </p>
      <div className="flex flex-col gap-3 mt-4 text-sm" style={{ color: 'var(--ink-muted)' }}>
        <label className="flex items-start gap-2">
          <Switch size="small" className="mt-0.5" checked={onTag} onChange={setOnTag} aria-label="Push images of tag builds" />
          <span>Push the image of a tag build when it passes. Any other passed image can be pushed from its build's page.</span>
        </label>
        <label className="flex items-start gap-2">
          <Switch size="small" className="mt-0.5" checked={latest} onChange={setLatest} aria-label="Also tag the newest release latest" />
          <span>Also tag it latest. Only for tag builds of a release version, such as 1.2.0, and only when the registry has no newer one.</span>
        </label>
      </div>
      <div className="flex flex-wrap gap-2 mt-4">
        <Button type="primary" disabled={!changed || !image.trim() || !username.trim() || (!target && !token)}
          loading={save.isPending} onClick={() => save.mutate()}>
          Save
        </Button>
        {target && (
          <>
            <Button disabled={changed} loading={check.isPending} onClick={() => check.mutate()}>Check access</Button>
            <Popconfirm title="Stop pushing this project's images?" description="The stored token is deleted. Pushed images stay."
              okText="Remove" onConfirm={() => remove.mutate()}>
              <Button danger icon={<TrashIcon />} loading={remove.isPending}>Remove</Button>
            </Popconfirm>
          </>
        )}
      </div>
    </section>
  )
}
