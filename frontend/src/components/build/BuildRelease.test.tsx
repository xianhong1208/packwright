import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { BuildRelease as Release, ReleaseOutcome } from '../../api/types'

const api = vi.hoisted(() => ({ getRelease: vi.fn(), publishRelease: vi.fn() }))
vi.mock('../../api/client', () => ({ taskApi: api }))

import BuildRelease from './BuildRelease'

const ready: Release = {
  repository: 'https://github.com/acme/shop', can_publish: true, publishing: false, suggested_tag: 'v1.2.0', last: null,
}
const done: ReleaseOutcome = {
  ok: true, tag: 'v1.2.0', by: 'tony', at: '2026-12-23T08:00:00+00:00', repository: ready.repository,
  url: 'https://github.com/acme/shop/releases/tag/v1.2.0', draft: true, files: [], error: null,
}

function show(release: Release) {
  api.getRelease.mockResolvedValue(release)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(<QueryClientProvider client={client}><BuildRelease taskId="t1" /></QueryClientProvider>)
}

beforeEach(() => { api.getRelease.mockReset(); api.publishRelease.mockReset() })

describe('Release of a build', () => {
  it('publishes under the suggested tag, or another one', async () => {
    api.publishRelease.mockResolvedValue({ ...ready, publishing: true })
    show(ready)
    const tag = await screen.findByLabelText('Tag to publish under')
    expect(tag).toHaveValue('v1.2.0')
    fireEvent.change(tag, { target: { value: 'v1.2.1 ' } })
    fireEvent.click(screen.getByRole('button', { name: /Publish/ }))
    await waitFor(() => expect(api.publishRelease).toHaveBeenCalledWith('t1', 'v1.2.1'))
    expect(await screen.findByRole('status')).toHaveTextContent('Uploading')
    expect(screen.queryByRole('button', { name: /Publish/ })).not.toBeInTheDocument()
  })

  it('links to the release and says that a draft is not public yet', async () => {
    show({ ...ready, last: done })
    expect(await screen.findByRole('link', { name: 'v1.2.0' })).toHaveAttribute('href', done.url)
    expect(screen.getByText(/make it public/)).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('says why it was not published and offers another attempt', async () => {
    show({ ...ready, last: { ...done, ok: false, url: null, draft: null, error: 'HTTP 401, the token was refused' } })
    expect(await screen.findByText(/HTTP 401, the token was refused/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Publish/ })).toBeEnabled()
  })

  it('offers nothing to someone who may not publish', async () => {
    show({ ...ready, can_publish: false })
    expect(await screen.findByText('Not published.')).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('is not there when the project publishes nowhere', async () => {
    const { container } = show({ ...ready, repository: null, can_publish: false })
    await waitFor(() => expect(api.getRelease).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })
})
