import { HistoryChart } from "./panels";
import { MonitoringPage } from "./MonitoringPage";

export default function MonitoringView() {
  return <MonitoringPage chart={id => <HistoryChart id={id} />} />;
}
