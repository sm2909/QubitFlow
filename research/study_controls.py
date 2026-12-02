"""Supplemental execution limits for registered large catalogue inputs."""
from qubitflow.simulator import Simulator


def execution_options(phase, spec):
    if phase == 'catalogue' and spec['family'] == 'shor':
        # The pinned generator's smallest input needs over 14 million beats
        # from supply alone. Keep the declared per-run wall deadline.
        return {'study_max_code_beats': 10**12}
    return {}


class ExtendedRunSimulator(Simulator):
    """Use the registered outer-run ceiling without changing rollout limits."""

    def run(self, timeout=120, max_beats=None, window=None):
        if max_beats is None:
            max_beats = (self.policy.options['study_max_code_beats'] if window is None
                         else 10_000_000)
        return super().run(timeout=timeout, max_beats=max_beats, window=window)
