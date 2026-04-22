import { useValues } from 'kea'
import { router } from 'kea-router'

import { LemonBanner } from 'lib/lemon-ui/LemonBanner/LemonBanner'
import { urls } from 'scenes/urls'

import { blockedRunsLogic } from './blockedRunsLogic'

export function BlockedRunsBanner({ id }: { id?: string }): JSX.Element | null {
    const safeId = id && id !== 'new' ? id : undefined
    const { blockedRuns, blockedRunsLoading } = useValues(blockedRunsLogic({ id: safeId ?? '' }))

    if (!safeId || blockedRunsLoading || blockedRuns.length === 0) {
        return null
    }

    return (
        <div className="px-4 pt-2">
            <LemonBanner
                type="warning"
                action={{
                    children: 'View blocked runs',
                    onClick: () => router.actions.push(urls.workflow(safeId, 'blocked_runs')),
                }}
            >
                {blockedRuns.length} workflow run{blockedRuns.length !== 1 ? 's were' : ' was'} blocked by a bug and did
                not complete. You can review and replay them.
            </LemonBanner>
        </div>
    )
}
