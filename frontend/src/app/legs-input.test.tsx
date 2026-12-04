// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { MissionParams } from "@/lib/types";
import { ADVISORY_PLAN } from "@/test/fixtures";
import { analyzeMission, stubBackend } from "@/test/planner";

import MissionPlanner from "./page";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

interface PlanBody {
  readonly mission_params: MissionParams;
}

function urlOf(input: string | URL | Request): string {
  if (typeof input === "string") {
    return input;
  }
  return input instanceof URL ? input.href : input.url;
}

/** Return the mission params of every plan request the page sent. */
function sentParams(): readonly MissionParams[] {
  const calls = vi.mocked(fetch).mock.calls;
  return calls
    .filter(([input]) => urlOf(input).endsWith("/api/plan"))
    .map(([, init]) => {
      const body = init?.body;
      if (typeof body !== "string") {
        throw new Error("plan request without a JSON body");
      }
      return (JSON.parse(body) as PlanBody).mission_params;
    });
}

async function analyzeWithLegs(legs: string | null): Promise<void> {
  stubBackend(ADVISORY_PLAN);
  render(<MissionPlanner />);
  const user = userEvent.setup();
  if (legs !== null) {
    const field = screen.getByLabelText("Legs (stop to stop)");
    await user.clear(field);
    if (legs !== "") {
      await user.type(field, legs);
    }
  }
  await analyzeMission(user);
}

describe("legs input", () => {
  it("sends one leg when the operator leaves the default", async () => {
    await analyzeWithLegs(null);
    expect(sentParams().map((params) => params.legs)).toEqual([1]);
  });

  it("sends the number of stop-to-stop legs the operator enters", async () => {
    await analyzeWithLegs("4");
    expect(sentParams().map((params) => params.legs)).toEqual([4]);
  });

  it("blocks an empty field like every other required field", async () => {
    await analyzeWithLegs("");
    expect(sentParams()).toEqual([]);
  });

  it.each(["0", "101", "2.5"])(
    "refuses %j legs before anything is sent",
    async (legs) => {
      await analyzeWithLegs(legs);
      expect(screen.getByRole("alert").textContent).toBe(
        "Legs must be a whole number from 1 to 100.",
      );
      expect(sentParams()).toEqual([]);
    },
  );
});

describe("maneuvering energy", () => {
  it("is its own row with its basis, so the rows add up to the total", async () => {
    await analyzeWithLegs(null);
    const row = (await screen.findByText("Maneuvering")).closest("tr");
    expect(row?.textContent).toContain("1.45");
    expect(row?.textContent).toContain("estimate, low confidence");
  });
});
