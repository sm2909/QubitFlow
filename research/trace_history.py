"""Disk-backed primitive and transaction history for long simulations."""
from collections import Counter, OrderedDict
import pickle
import tempfile
import zlib

from qubitflow.simulator import Simulator
from large_recovery import LargeSimulator


class Records:
    """Append-only private scratch file. Index by block to bound resident history."""
    block_size = 256

    def __init__(self, directory):
        self.file = tempfile.TemporaryFile(dir=directory)
        self.offsets = []
        self.tail = []
        self.cache = OrderedDict()

    def append(self, row):
        self.tail.append(row)
        if len(self.tail) == self.block_size:
            self.file.seek(0, 2)
            self.offsets.append(self.file.tell())
            self.file.write(zlib.compress(pickle.dumps(self.tail, protocol=5), level=1))
            self.tail = []

    def __len__(self):
        return len(self.offsets) * self.block_size + len(self.tail)

    def __getitem__(self, index):
        if not 0 <= index < len(self):
            raise IndexError(index)
        block, offset = divmod(index, self.block_size)
        if block == len(self.offsets):
            return self.tail[offset]
        if block not in self.cache:
            start = self.offsets[block]
            self.file.seek(0, 2)
            end = self.offsets[block+1] if block+1 < len(self.offsets) else self.file.tell()
            self.file.seek(start)
            self.cache[block] = pickle.loads(zlib.decompress(self.file.read(end-start)))
            if len(self.cache) > 8:
                self.cache.popitem(last=False)
        self.cache.move_to_end(block)
        return self.cache[block][offset]


class HistorySimulator(LargeSimulator):
    def __init__(self, circuit, config, directory, policy="lsqca", options=None):
        super().__init__(circuit, config, policy, options)
        self.records = Records(directory)
        self.transactions = Records(directory)
        self.counts = Counter()
        self.displaced = 0

    def clone(self, keep_history=True):
        if keep_history:
            raise ValueError("Disk-backed history is append-only")
        # Rollouts only need simulator state. The live trace and transactions
        # hold open scratch files and must stay with the live simulation.
        state = Simulator.__new__(Simulator)
        state.__dict__ = vars(self).copy()
        for field in ("records", "counts", "displaced"):
            del state.__dict__[field]
        state.transactions = []
        return state.clone(keep_history=False)

    def _record(self, primitive):
        # commit sets the transaction ID before assigning a primitive ID.
        primitive.id = self.next_primitive
        self.next_primitive += 1
        self.records.append(vars(primitive))
        self.counts[primitive.kind] += 1
        self.movement_count += len(primitive.moves)
        if primitive.kind in {"line_shift", "slide"}:
            self.displaced += len(primitive.moves)

    def result(self):
        result = Simulator.result(self)
        result["primitives"] = self.records
        result["metrics"].update(loads=self.counts["load"], stores=self.counts["store"],
                                 primitive_movements=self.movement_count, displaced_states=self.displaced)
        return result
