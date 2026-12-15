"""AlgorithmLab — generational backtest evolution.

Per plan Step 32:
  - Population 10
  - Generations every 6 hours
  - Champion auto-promotes only if fitness > current * 1.05 (stricter than the
    optimizer's 1.02 — Lab is exploratory; we don't want noise champions
    overwriting production)
  - Persists population_json + champion_genome_json per generation

Champion fitness comes from a backtest replay of historical trades against
the genome's exit rules. For the MVP we use the same lightweight `replay`
helper as the optimizer (Step 26 evaluator).
"""
from __future__ import annotations

import random
from collections.abc import Awaitable, Callable
from dataclasses import asdict, fields
from datetime import UTC, datetime

import structlog

from app.modules.ai_lab.algorithm_evolution import (
    GENE_BOUNDS,
    Genome,
    crossover,
    diversity_penalty,
    mutate,
    random_genome,
    tournament,
)

log = structlog.get_logger("ai_lab.algorithm_lab")

POPULATION_SIZE = 10
ELITISM_COUNT = 2
TOURNAMENT_K = 3
PROMOTION_THRESHOLD = 1.05
CROSSOVER_PROB = 0.7
MUTATION_PROB = 0.6


FitnessFn = Callable[[Genome], Awaitable[float]]


class AlgorithmLab:
    def __init__(
        self,
        *,
        fitness_fn: FitnessFn,
        evolution_repo=None,
        broadcaster=None,
        seed: int | None = None,
    ):
        self.fitness_fn = fitness_fn
        self.evolution_repo = evolution_repo
        self.broadcaster = broadcaster
        self.rng = random.Random(seed)
        self.population: list[Genome] = []
        self.generation: int = 0
        self.champion: Genome | None = None

    def seed_population(self) -> None:
        self.population = [random_genome(self.rng) for _ in range(POPULATION_SIZE)]
        self.generation = 0

    async def run_generation(self) -> dict:
        if not self.population:
            self.seed_population()
        started = datetime.now(UTC)

        # 1. Evaluate fitness for any genome that doesn't have a fitness yet.
        for g in self.population:
            if g.fitness == 0.0:
                try:
                    g.fitness = await self.fitness_fn(g)
                except Exception as e:
                    log.warning("ai_lab.fitness_err", err=str(e))
                    g.fitness = -1.0

        # 2. Apply diversity penalty against current champion.
        if self.champion is not None:
            for g in self.population:
                g.fitness += diversity_penalty(g, self.champion)

        # 3. Sort by fitness desc.
        self.population.sort(key=lambda g: g.fitness, reverse=True)

        best = self.population[0]
        mean_fitness = sum(g.fitness for g in self.population) / len(self.population)

        log.info(
            "ai_lab.generation_complete",
            generation=self.generation,
            best_fitness=best.fitness,
            mean_fitness=mean_fitness,
            champion_promoted=False,
        )

        # 4. Champion promotion check (auto-promote only if 1.05× current).
        promoted = False
        if (
            self.champion is None
            or best.fitness > self.champion.fitness * PROMOTION_THRESHOLD
        ):
            self.champion = best
            promoted = True
            log.info(
                "ai_lab.champion_promoted",
                generation=self.generation,
                fitness=best.fitness,
            )

        # 5. Persist generation.
        if self.evolution_repo is not None:
            try:
                await self.evolution_repo.insert(
                    gen_number=self.generation,
                    started_at=started,
                    finished_at=datetime.now(UTC),
                    population_json=[asdict(g) for g in self.population],
                    best_fitness=best.fitness,
                    mean_fitness=mean_fitness,
                    champion_genome_json=asdict(self.champion) if self.champion else None,
                )
            except Exception as e:
                log.warning("ai_lab.persist_err", err=str(e))

        if self.broadcaster is not None:
            self.broadcaster.publish(
                "EVOLUTION",
                {
                    "generation": self.generation,
                    "best_fitness": best.fitness,
                    "mean_fitness": mean_fitness,
                    "champion_promoted": promoted,
                    "champion_fitness": self.champion.fitness if self.champion else None,
                    "ts": datetime.now(UTC).isoformat(),
                },
            )
            self.broadcaster.publish(
                "LOGS",
                {
                    "ts": datetime.now(UTC).isoformat(),
                    "level": "NOTIFY",
                    "module": "ai_lab.algorithm_lab",
                    "message": (
                        f"Generation {self.generation} complete — "
                        f"best fitness: {best.fitness:.3f}"
                    ),
                },
            )

        # 6. Build next generation.
        elites = self.population[:ELITISM_COUNT]
        next_gen: list[Genome] = list(elites)
        while len(next_gen) < POPULATION_SIZE:
            parent_a = tournament(self.population, k=TOURNAMENT_K, rng=self.rng)
            parent_b = tournament(self.population, k=TOURNAMENT_K, rng=self.rng)
            if self.rng.random() < CROSSOVER_PROB:
                child = crossover(parent_a, parent_b, rng=self.rng)
            else:
                child = parent_a
            if self.rng.random() < MUTATION_PROB:
                child = mutate(child, generation=self.generation, rng=self.rng)
            child.fitness = 0.0  # force re-eval next generation
            next_gen.append(child)

        self.population = next_gen
        self.generation += 1

        return {
            "generation": self.generation - 1,
            "best_fitness": best.fitness,
            "mean_fitness": mean_fitness,
            "champion_promoted": promoted,
        }

    def champion_dict(self) -> dict | None:
        if self.champion is None:
            return None
        d = asdict(self.champion)
        d["bounds"] = {k: list(v) for k, v in GENE_BOUNDS.items()}
        d["genes"] = [f.name for f in fields(self.champion) if f.name in GENE_BOUNDS]
        return d
