import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { taskApi } from '../../api/client'
import { triggerDownload } from '../../utils/download'
import BuildRecordFiles from './BuildRecordFiles'

vi.mock('../../utils/download', () => ({ triggerDownload: vi.fn() }))

const FILES = ['SHA256SUMS', 'manifest.json', 'sbom.cdx.json']

describe('BuildRecordFiles', () => {
  beforeEach(() => vi.restoreAllMocks())

  it('downloads the file that was clicked', async () => {
    const blob = new Blob(['x'])
    const get = vi.spyOn(taskApi, 'getBuildRecord').mockResolvedValue(blob)
    render(<BuildRecordFiles taskId="t1" records={{ files: FILES, components: 12, notes: [], error: null }} />)
    expect(screen.getByText(/12 components/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'sbom.cdx.json' }))
    await waitFor(() => expect(triggerDownload).toHaveBeenCalledWith(blob, 'sbom.cdx.json'))
    expect(get).toHaveBeenCalledWith('t1', 'sbom.cdx.json')
  })

  it('says what is not covered', () => {
    render(<BuildRecordFiles taskId="t1" records={{ files: FILES, components: 1, notes: ['Syft is not installed'], error: null }} />)
    expect(screen.getByText('Syft is not installed')).toBeTruthy()
  })

  it('says why there are no files, and offers none', () => {
    render(<BuildRecordFiles taskId="t1" records={{ files: [], components: 0, notes: [], error: 'OSError: disk full' }} />)
    expect(screen.getByText(/disk full/)).toBeTruthy()
    expect(screen.queryByRole('button')).toBeNull()
  })
})
