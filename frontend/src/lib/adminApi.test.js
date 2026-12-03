import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./supabaseClient", () => ({
  supabase: {
    auth: {
      getSession: async () => ({
        data: { session: { access_token: "ops-token" } },
      }),
    },
    from: () => {
      throw new Error("supabase-js must not be used in this test");
    },
  },
  isSupabaseConfigured: true,
}));

import { adminApi } from "./adminApi";

function jsonResponse(body, { ok = true, status = 200 } = {}) {
  return {
    ok,
    status,
    headers: {
      get: (name) => (name === "content-type" ? "application/json" : null),
    },
    json: async () => body,
  };
}

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn());
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("adminApi.resetCandidateAssessment", () => {
  it("POSTs to the admin reset endpoint with the bearer token", async () => {
    const payload = {
      success: true,
      message: "Candidate assessment successfully reset",
    };
    fetch.mockResolvedValue(jsonResponse(payload));

    const candidateId = "11111111-1111-1111-1111-111111111111";
    await expect(
      adminApi.resetCandidateAssessment(candidateId),
    ).resolves.toEqual(payload);

    const [url, init] = fetch.mock.calls[0];
    expect(url).toMatch(
      new RegExp(`/api/v1/admin/candidates/${candidateId}/reset$`),
    );
    expect(init.method).toBe("POST");
    expect(init.headers.Authorization).toBe("Bearer ops-token");
  });
});

describe("adminApi.getCandidateModules", () => {
  it("GETs per-assessment progress with the bearer token", async () => {
    const modules = [
      {
        assessment_id: "a1",
        status: "time_up",
        answered_questions: 7,
        total_questions: 10,
      },
    ];
    fetch.mockResolvedValue(jsonResponse(modules));

    const candidateId = "33333333-3333-3333-3333-333333333333";
    await expect(adminApi.getCandidateModules(candidateId)).resolves.toEqual(
      modules,
    );

    const [url, init] = fetch.mock.calls[0];
    expect(url).toMatch(
      new RegExp(`/api/v1/admin/candidates/${candidateId}/modules$`),
    );
    expect(init.method ?? "GET").toBe("GET");
    expect(init.headers.Authorization).toBe("Bearer ops-token");
  });
});

describe("adminApi.softDeleteCandidate", () => {
  it("POSTs to the admin soft-delete endpoint with the bearer token", async () => {
    const payload = {
      success: true,
      message: "Candidate successfully deleted",
    };
    fetch.mockResolvedValue(jsonResponse(payload));

    const candidateId = "22222222-2222-2222-2222-222222222222";
    await expect(adminApi.softDeleteCandidate(candidateId)).resolves.toEqual(
      payload,
    );

    const [url, init] = fetch.mock.calls[0];
    expect(url).toMatch(
      new RegExp(`/api/v1/admin/candidates/${candidateId}/soft-delete$`),
    );
    expect(init.method).toBe("POST");
    expect(init.headers.Authorization).toBe("Bearer ops-token");
  });
});

describe("adminApi.extractJdFromPdf", () => {
  it("posts the file as multipart FormData without a JSON content type", async () => {
    const payload = {
      text: "Senior Analyst JD",
      page_count: 2,
      char_count: 17,
      truncated: false,
    };
    fetch.mockResolvedValue(jsonResponse(payload));

    const file = new File(["%PDF-fake"], "jd.pdf", { type: "application/pdf" });
    await expect(adminApi.extractJdFromPdf(file)).resolves.toEqual(payload);

    const [url, init] = fetch.mock.calls[0];
    expect(url).toMatch(/\/api\/v1\/packages\/jd\/extract-pdf$/);
    expect(init.method).toBe("POST");
    expect(init.headers.Authorization).toBe("Bearer ops-token");
    expect(init.headers["Content-Type"]).toBeUndefined();
    expect(init.body).toBeInstanceOf(FormData);
    expect(init.body.get("file")).toBe(file);
  });

  it("surfaces the scanned-PDF 422 message verbatim", async () => {
    fetch.mockResolvedValue(
      jsonResponse(
        {
          detail:
            "No text could be extracted from this PDF. It looks scanned or image-only — paste the job description text instead.",
        },
        { ok: false, status: 422 },
      ),
    );

    const file = new File(["%PDF-fake"], "scan.pdf", {
      type: "application/pdf",
    });
    await expect(adminApi.extractJdFromPdf(file)).rejects.toThrow(
      /scanned or image-only/,
    );
  });
});
