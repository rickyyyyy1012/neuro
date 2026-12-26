import { describe, expect, it } from "vitest";

import { commonTopics, countTopics, hueOf, withTopic } from "./topics";

const fact = (category: string | null, ...topics: string[]) => ({ category, topics });
const short = (topics: ReturnType<typeof countTopics>) => topics.map(({ name, facts }) => `${name} ${facts}`);

describe("countTopics", () => {
  it("puts the most common first, then goes by name", () => {
    expect(short(countTopics([fact("food", "tea"), fact("food"), fact(null, "music"), fact(null, "art")]))).toEqual(["food 2", "art 1", "music 1", "tea 1"]);
    expect(countTopics([])).toEqual([]);
  });
  it("ignores capitals, and takes the name that is used most", () => {
    expect(countTopics([fact("music"), fact("Music"), fact(null, "Music")])).toEqual([{ key: "music", name: "Music", facts: 3 }]);
  });
  it("does not depend on the order of the memories when two ways to write it are equally common", () => {
    const [one, other] = [fact("Music"), fact("music")];
    expect(countTopics([one, other])).toEqual(countTopics([other, one]));
  });
  it("counts a memory once, also if it has the topic twice", () => {
    expect(countTopics([fact("Music", "music", "MUSIC")])).toMatchObject([{ key: "music", facts: 1 }]);
  });
  it("leaves out the mark of a pinned memory", () => {
    expect(short(countTopics([fact("food", "pinned"), fact("pinned"), fact(null, "Pinned")]))).toEqual(["food 1"]);
  });
  it("keeps the topics of those that are just forgotten, without counting them", () => {
    expect(short(countTopics([fact("food")], [fact("Food", "tea")]))).toEqual(["food 1", "tea 0"]);
  });
});

describe("commonTopics", () => {
  const topics = countTopics([fact("a"), fact("a"), fact("a"), fact("b"), fact("b"), fact("c"), fact("d")]);

  it("takes the first ones", () => {
    expect(short(commonTopics(topics, "", 2))).toEqual(["a 3", "b 2"]);
    expect(short(commonTopics(topics, "b", 2))).toEqual(["a 3", "b 2"]);
    expect(commonTopics(topics, "")).toEqual(topics);
  });
  it("keeps the chosen one among them", () => {
    expect(short(commonTopics(topics, "d", 2))).toEqual(["a 3", "d 1"]);
    expect(short(commonTopics(topics, "gone", 2))).toEqual(["a 3", "b 2"]);
  });
});

describe("withTopic", () => {
  const facts = [fact("Music"), fact("food", "music", "pinned"), fact("food")];

  it("finds a topic however it is written", () => {
    expect(withTopic(facts, "music")).toEqual(facts.slice(0, 2));
    expect(withTopic(facts, "tea")).toEqual([]);
  });
  it("gives all of them without a topic", () => {
    expect(withTopic(facts, "")).toBe(facts);
  });
});

it("gives a topic the same colour however it is written", () => {
  expect(hueOf("Music")).toBe(hueOf("music"));
  expect(hueOf("music")).not.toBe(hueOf("food"));
});
