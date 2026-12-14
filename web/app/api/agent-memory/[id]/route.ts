import { NextRequest, NextResponse } from "next/server";
import { listAgentMemory } from "@/lib/queries";
import { listLearningForAgent } from "@/lib/agent-chat/repo";
import { AgentMemorySchema } from "@/lib/schemas";

export const dynamic = "force-dynamic";

export async function GET(
  req: NextRequest,
  { params }: { params: Promise<{ id: string }> },
) {
  try {
    const { id } = await params;
    const { searchParams } = new URL(req.url);
    const includeCold = searchParams.get("include_cold") === "true";
    const agentId = decodeURIComponent(id);
    // #335: what the agent learned leads the Memory panel. A learning read
    // that fails must not take the work history down with it.
    const [memory, learned] = await Promise.all([
      listAgentMemory(agentId, includeCold),
      listLearningForAgent(agentId, 5).catch((err: unknown) => {
        console.error("[/api/agent-memory/:id] learning", err);
        return [];
      }),
    ]);
    return NextResponse.json({
      memory: memory.map((record) => AgentMemorySchema.parse(record)),
      learned,
    });
  } catch (err) {
    console.error("[/api/agent-memory/:id]", err);
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "internal" },
      { status: 500 },
    );
  }
}
