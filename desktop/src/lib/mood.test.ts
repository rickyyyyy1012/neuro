import { expect, it } from "vitest";

import { moodColor } from "./mood";

it("stays around the blue of the app, whatever the service sends", () => {
  expect(moodColor({ energy: 0.5, mischief: 0.5 })).toBe("hsl(200 100% 75%)"); // --accent
  expect(moodColor({})).toBe("hsl(200 100% 75%)");
  expect(moodColor({ energy: 1, mischief: 0 })).toBe("hsl(182 100% 79%)");
  expect(moodColor({ energy: -5, mischief: 9 })).toBe("hsl(218 100% 71%)");
  expect(moodColor({ energy: Number.NaN, mischief: "red;" as never })).toBe("hsl(200 100% 75%)");
});
