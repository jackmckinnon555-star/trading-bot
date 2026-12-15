"""Genetic operators — mutation, crossover, tournament selection.

Per plan Step 31: 9-gene Genome:
  5 factor weights (F1..F5; F6/F7/F8 are passthrough — engine assigns)
  atr_stop_mult
  atr_target_mult
  hold_mult
  min_score

Mutation: per-gene Gaussian σ scales with generation (decaying). Crossover:
uniform with 30% blend. Tournament: k=3. Elitism: top 2 carry through.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, fields, replace

GENE_BOUNDS: dict[str, tuple[float, float]] = {
    "w_f1": (0.0, 0.40),
    "w_f2": (0.0, 0.40),
    "w_f3": (0.0, 0.40),
    "w_f4": (0.0, 0.30),
    "w_f5": (0.0, 0.30),
    "atr_stop_mult": (1.0, 4.0),
    "atr_target_mult": (1.5, 6.0),
    "hold_mult": (0.5, 3.0),
    "min_score": (0.5, 3.0),
}


@dataclass(slots=True)
class Genome:
    w_f1: float = 0.18
    w_f2: float = 0.12
    w_f3: float = 0.18
    w_f4: float = 0.12
    w_f5: float = 0.10
    atr_stop_mult: float = 2.0
    atr_target_mult: float = 4.0
    hold_mult: float = 2.0
    min_score: float = 1.5
    fitness: float = 0.0

    def clip(self) -> Genome:
        new = replace(self)
        for f in fields(self):
            if f.name not in GENE_BOUNDS:
                continue
            lo, hi = GENE_BOUNDS[f.name]
            v = getattr(new, f.name)
            setattr(new, f.name, max(lo, min(hi, v)))
        return new


def random_genome(rng: random.Random) -> Genome:
    g = Genome(
        w_f1=rng.uniform(*GENE_BOUNDS["w_f1"]),
        w_f2=rng.uniform(*GENE_BOUNDS["w_f2"]),
        w_f3=rng.uniform(*GENE_BOUNDS["w_f3"]),
        w_f4=rng.uniform(*GENE_BOUNDS["w_f4"]),
        w_f5=rng.uniform(*GENE_BOUNDS["w_f5"]),
        atr_stop_mult=rng.uniform(*GENE_BOUNDS["atr_stop_mult"]),
        atr_target_mult=rng.uniform(*GENE_BOUNDS["atr_target_mult"]),
        hold_mult=rng.uniform(*GENE_BOUNDS["hold_mult"]),
        min_score=rng.uniform(*GENE_BOUNDS["min_score"]),
    )
    return g.clip()


def mutate(
    g: Genome,
    *,
    generation: int,
    rng: random.Random,
    base_sigma: float = 0.20,
    sigma_decay: float = 0.95,
) -> Genome:
    """Per-gene Gaussian mutation. σ decays with generation so search
    narrows over time."""
    sigma = base_sigma * (sigma_decay ** max(0, generation))
    new = replace(g)
    for f in fields(g):
        if f.name not in GENE_BOUNDS:
            continue
        lo, hi = GENE_BOUNDS[f.name]
        span = hi - lo
        delta = rng.gauss(0.0, sigma * span)
        cur = getattr(new, f.name)
        setattr(new, f.name, cur + delta)
    return new.clip()


def crossover(
    a: Genome, b: Genome, *, rng: random.Random, blend_prob: float = 0.30
) -> Genome:
    """Uniform crossover with 30% blend chance per gene."""
    child = replace(a)
    for f in fields(a):
        if f.name not in GENE_BOUNDS:
            continue
        if rng.random() < blend_prob:
            t = rng.random()
            v = t * getattr(a, f.name) + (1 - t) * getattr(b, f.name)
        else:
            v = getattr(a, f.name) if rng.random() < 0.5 else getattr(b, f.name)
        setattr(child, f.name, v)
    return child.clip()


def tournament(
    population: list[Genome], *, k: int, rng: random.Random
) -> Genome:
    pool = rng.sample(population, min(k, len(population)))
    return max(pool, key=lambda g: g.fitness)


def diversity_penalty(child: Genome, champion: Genome) -> float:
    """If correlation with the current champion (computed across the 9 genes
    treated as a vector) exceeds 0.9, return -1.0 (subtractive penalty)."""
    a = [getattr(child, f.name) for f in fields(child) if f.name in GENE_BOUNDS]
    b = [getattr(champion, f.name) for f in fields(champion) if f.name in GENE_BOUNDS]
    if len(a) != len(b) or len(a) < 2:
        return 0.0
    ma = sum(a) / len(a)
    mb = sum(b) / len(b)
    cov = sum((a[i] - ma) * (b[i] - mb) for i in range(len(a)))
    var_a = sum((x - ma) ** 2 for x in a)
    var_b = sum((x - mb) ** 2 for x in b)
    if var_a <= 0 or var_b <= 0:
        return 0.0
    rho = cov / math.sqrt(var_a * var_b)
    return -1.0 if rho > 0.9 else 0.0
