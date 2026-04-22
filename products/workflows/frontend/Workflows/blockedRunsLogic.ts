import { actions, afterMount, kea, key, listeners, path, props, reducers } from 'kea'
import { loaders } from 'kea-loaders'

import api from 'lib/api'
import { lemonToast } from 'lib/lemon-ui/LemonToast/LemonToast'

import type { blockedRunsLogicType } from './blockedRunsLogicType'

export interface BlockedRun {
    instance_id: string
    timestamp: string
    action_id: string | null
    event_uuid: string | null
    message: string
}

export interface BlockedRunsLogicProps {
    id: string
}

export const blockedRunsLogic = kea<blockedRunsLogicType>([
    path(['products', 'workflows', 'frontend', 'Workflows', 'blockedRunsLogic']),
    props({} as BlockedRunsLogicProps),
    key((props) => props.id),
    actions({
        toggleRunSelection: (instanceId: string) => ({ instanceId }),
        selectAllRuns: true,
        clearSelection: true,
        replaySelectedRuns: true,
    }),
    loaders(({ props }) => ({
        blockedRuns: [
            [] as BlockedRun[],
            {
                loadBlockedRuns: async () => {
                    const response = await api.hogFlows.getBlockedRuns(props.id)
                    return response.results
                },
            },
        ],
    })),
    reducers({
        selectedRunIds: [
            new Set<string>() as Set<string>,
            {
                toggleRunSelection: (state, { instanceId }) => {
                    const next = new Set(state)
                    if (next.has(instanceId)) {
                        next.delete(instanceId)
                    } else {
                        next.add(instanceId)
                    }
                    return next
                },
                selectAllRuns: (_, __, ___, { blockedRuns }) =>
                    new Set(blockedRuns.map((r: BlockedRun) => r.instance_id)),
                clearSelection: () => new Set<string>(),
                loadBlockedRunsSuccess: () => new Set<string>(),
            },
        ],
    }),
    listeners(({ actions, values, props }) => ({
        replaySelectedRuns: async () => {
            const runs = values.blockedRuns.filter((r) => values.selectedRunIds.has(r.instance_id))
            const replayable = runs.filter((r) => r.event_uuid && r.action_id)

            if (replayable.length === 0) {
                lemonToast.warning('No replayable runs selected (missing event UUID or action ID)')
                return
            }

            let succeeded = 0
            let failed = 0

            for (const run of replayable) {
                try {
                    await api.hogFlows.replayBlockedRun(props.id, {
                        event_uuid: run.event_uuid!,
                        action_id: run.action_id!,
                    })
                    succeeded++
                } catch {
                    failed++
                }
            }

            if (succeeded > 0) {
                lemonToast.success(`Queued ${succeeded} run${succeeded !== 1 ? 's' : ''} for replay`)
            }
            if (failed > 0) {
                lemonToast.error(`Failed to replay ${failed} run${failed !== 1 ? 's' : ''}`)
            }

            actions.loadBlockedRuns()
        },
    })),
    afterMount(({ actions }) => {
        actions.loadBlockedRuns()
    }),
])
