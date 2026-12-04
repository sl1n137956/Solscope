import { BacktestWorkspace } from "./workspace";
import "../research.css";

export default async function BacktestsPage({ searchParams }: { searchParams: Promise<{ strategy?: string }> }) {
  const { strategy } = await searchParams;
  return <BacktestWorkspace requestedStrategy={strategy} />;
}
