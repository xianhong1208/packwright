import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ImageTarget } from '../../api/types'

const api = vi.hoisted(() => ({
  imageTarget: vi.fn(), setImageTarget: vi.fn(), removeImageTarget: vi.fn(), checkImageTarget: vi.fn(),
}))
vi.mock('../../api/client', () => ({ projectApi: api }))

import ImageRegistry from './ImageRegistry'

const target: ImageTarget = {
  image: 'ghcr.io/acme/shop', username: 'acme', token_hint: 'WXYZ', on_tag: true, latest: false,
  created_by: 'tony', updated_at: '2026-12-23T08:00:00',
}

function show(current: ImageTarget | null, canEdit = true) {
  api.imageTarget.mockResolvedValue(current)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(<QueryClientProvider client={client}><ImageRegistry projectId={3} canEdit={canEdit} /></QueryClientProvider>)
}

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset()
  api.checkImageTarget.mockResolvedValue({ ok: true, error: null })
})

describe('Where a project pushes its images', () => {
  it('needs an address, a user name and a token, and leaves latest alone by default', async () => {
    api.setImageTarget.mockResolvedValue(target)
    show(null)
    const save = await screen.findByRole('button', { name: 'Save' })
    fireEvent.change(screen.getByLabelText('Image'), { target: { value: 'ghcr.io/acme/shop' } })
    fireEvent.change(screen.getByLabelText('Token'), { target: { value: 'pat' } })
    expect(save).toBeDisabled()
    fireEvent.change(screen.getByLabelText('User name'), { target: { value: 'acme' } })
    fireEvent.click(save)
    await waitFor(() => expect(api.setImageTarget).toHaveBeenCalledWith(3, {
      image: 'ghcr.io/acme/shop', username: 'acme', token: 'pat', on_tag: true, latest: false,
    }))
    await waitFor(() => expect(api.checkImageTarget).toHaveBeenCalledWith(3))
  })

  it('keeps the stored token when only a switch changes', async () => {
    api.setImageTarget.mockResolvedValue({ ...target, latest: true })
    show(target)
    fireEvent.click(await screen.findByRole('switch', { name: 'Also tag the newest release latest' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.setImageTarget).toHaveBeenCalledWith(3, {
      image: target.image, username: 'acme', on_tag: true, latest: true,
    }))
  })

  it('shows others where it pushes, without a form', async () => {
    show(target, false)
    expect(await screen.findByText(target.image)).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Token')).not.toBeInTheDocument()
  })
})
