/** The topics of memories, to filter by. Capitals do not matter: she writes the same topic now one way, now another. */
import { factLabels } from "./format";
import type { Fact } from "./types";

type Labelled = Pick<Fact, "category" | "topics">;

export interface Topic {
  /** The same for every way to write it. */
  key: string;
  /** As it is written most often. */
  name: string;
  /** How many memories have it. */
  facts: number;
}

const keyOf = (label: string) => label.toLowerCase();

/** What a row shows as its labels. "pinned" is left out however it is written: it would look like a filter for the pinned ones. */
const topicsOf = (fact: Labelled) => factLabels(fact).filter((label) => keyOf(label) !== "pinned");

/** The same colour for a topic wherever it is. */
export const hueOf = (label: string) => [...keyOf(label)].reduce((sum, letter) => (sum * 31 + letter.charCodeAt(0)) % 360, 7);

/** Every topic, the most common first. Those of `gone` are there too but do not count, so that a filter stays while they can come back. */
export function countTopics(facts: Labelled[], gone: Labelled[] = []): Topic[] {
  const counts = new Map<string, number>();
  const names = new Map<string, Map<string, number>>(); // how often each way to write it is used
  const add = (fact: Labelled, one: 0 | 1) => {
    const labels = topicsOf(fact);
    for (const key of new Set(labels.map(keyOf))) counts.set(key, (counts.get(key) ?? 0) + one);
    for (const label of labels) {
      const written = names.get(keyOf(label)) ?? new Map<string, number>();
      names.set(keyOf(label), written.set(label, (written.get(label) ?? 0) + one));
    }
  };
  for (const fact of facts) add(fact, 1);
  for (const fact of gone) add(fact, 0);
  return [...counts]
    .map(([key, facts]) => ({ key, facts, name: mostUsed(names.get(key) ?? new Map([[key, 0]])) }))
    .sort((a, b) => b.facts - a.facts || a.name.localeCompare(b.name));
}

const mostUsed = (written: Map<string, number>) => [...written].sort(([a, x], [b, y]) => y - x || a.localeCompare(b))[0][0];

/** The first ones. The chosen one stays among them, also when others have become more common meanwhile. */
export function commonTopics(topics: Topic[], chosen: string, limit = 10): Topic[] {
  const common = topics.slice(0, limit);
  const left = topics.slice(limit).find(({ key }) => key === chosen);
  return left ? [...common.slice(0, -1), left] : common;
}

/** Those that have the topic with this key, or all of them if it is empty. */
export const withTopic = <T extends Labelled>(facts: T[], key: string): T[] =>
  key ? facts.filter((fact) => topicsOf(fact).some((label) => keyOf(label) === key)) : facts;
