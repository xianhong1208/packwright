import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReleaseTarget } from '../../api/types'

const api = vi.hoisted(() => ({
  releaseTarget: vi.fn(), setReleaseTarget: vi.fn(), removeReleaseTarget: vi.fn(), checkReleaseTarget: vi.fn(),
}))
vi.mock('../../api/client', () => ({ projectApi: api }))

import Releases from './Releases'

const target: ReleaseTarget = {
  kind: 'gitea', url: 'https://git.example.com/acme/shop', token_hint: 'WXYZ', on_tag: true, draft: true,
  created_by: 'tony', updated_at: '2026-12-23T08:00:00',
}

function show(current: ReleaseTarget | null, canEdit = true) {
  api.releaseTarget.mockResolvedValue(current)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(<QueryClientProvider client={client}><Releases projectId={3} canEdit={canEdit} /></QueryClientProvider>)
}

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset()
  api.checkReleaseTarget.mockResolvedValue({ ok: true, error: null })
})

describe('Where a project publishes', () => {
  it('needs an address and a token, and starts with drafts from tag builds', async () => {
    api.setReleaseTarget.mockResolvedValue(target)
    show(null)
    const save = await screen.findByRole('button', { name: 'Save' })
    fireEvent.change(screen.getByLabelText('Repository'), { target: { value: 'https://github.com/acme/shop' } })
    expect(save).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Token'), { target: { value: 'pat' } })
    fireEvent.click(save)
    await waitFor(() => expect(api.setReleaseTarget).toHaveBeenCalledWith(3, {
      kind: 'github', url: 'https://github.com/acme/shop', token: 'pat', on_tag: true, draft: true,
    }))
    await waitFor(() => expect(api.checkReleaseTarget).toHaveBeenCalledWith(3))
  })

  it('keeps the stored token when only a switch changes', async () => {
    api.setReleaseTarget.mockResolvedValue({ ...target, draft: false })
    show(target)
    fireEvent.click(await screen.findByRole('switch', { name: 'Create releases as drafts' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.setReleaseTarget).toHaveBeenCalledWith(3, {
      kind: 'gitea', url: target.url, on_tag: true, draft: false,
    }))
  })

  it('shows others where it publishes, without a form', async () => {
    show(target, false)
    expect(await screen.findByText(target.url)).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Token')).not.toBeInTheDocument()
  })
})
