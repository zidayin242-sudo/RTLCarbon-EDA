"""Regression checks for execution by the official LangGraph runtime."""
import subprocess
import sys
import unittest
from unittest.mock import patch

from rtlcarbon import langgraph_agent as agent


class LangGraphExecutionTests(unittest.TestCase):
    def run_graph(self, verdicts, caller=None):
        events = []
        session = {
            "top": "example", "baseline_profile": {"circuit_type": "combinational"},
            "baseline_ppa": {"official": {"area_um2": 10.0, "ltp_depth": 3}},
            "rounds": [], "best_round": 0, "last_error_log": "", "converged": False,
        }

        def evaluate(state, **kwargs):
            verdict = verdicts[len(state["rounds"])]
            record = {"round": len(state["rounds"]) + 1, "equiv": verdict,
                      "off_area": 9.0, "off_ltp": 3, "accepted": verdict == "PASS",
                      "reason": "test result"}
            state["rounds"].append(record)
            state["last_error_log"] = "repair needed" if verdict == "FAIL" else ""
            state["converged"] = len(state["rounds"]) == len(verdicts)
            events.append(verdict)
            return record

        def finalize(state):
            return {
                "agent_runtime": state["agent_runtime"], "best_round": 0,
                "baseline_official_area": 10.0, "optimized_official_area": 10.0,
                "official_area_delta_pct": 0.0, "baseline_official_ltp": 3,
                "optimized_official_ltp": 3, "total_tokens": 0, "total_runtime_sec": 0,
            }

        with patch.object(agent, "init_session", return_value=session), \
             patch.object(agent, "build_closed_loop_prompt", side_effect=lambda s, **k: "repair" if s["last_error_log"] else "refine"), \
             patch.object(agent, "evaluate_candidate_step", side_effect=evaluate), \
             patch.object(agent, "finalize_case_report", side_effect=finalize):
            prompts = []
            def generate(prompt, thinking=False):
                prompts.append(prompt)
                if caller:
                    return caller(prompt)
                return "module example; endmodule", 1, 1, 0.01
            graph = agent.build_rtl_optimization_graph(generate, log_fn=lambda message: None)
            self.assertEqual(type(graph).__module__, "langgraph.graph.state")
            result = agent.invoke_rtl_optimization_graph(graph, {
                "baseline_path": "unused.v", "outdir": "unused", "workdir": "unused",
                "max_rounds": len(verdicts),
            })
        return result, events, prompts

    def test_error_repair_and_ppa_refinement_reach_final_output(self):
        result, events, prompts = self.run_graph(["FAIL", "PASS", "PASS"])
        self.assertEqual(events, ["FAIL", "PASS", "PASS"])
        self.assertEqual(prompts, ["refine", "repair", "refine"])
        self.assertTrue(result["final_metrics"]["agent_runtime"]["official"])

    def test_requested_rounds_can_exceed_default_graph_step_limit(self):
        result, events, _ = self.run_graph(["FAIL"] * 12)
        self.assertEqual(len(events), 12)
        self.assertIn("final_metrics", result)

    def test_model_failure_finalizes_without_evaluating_empty_rtl(self):
        def fail(prompt):
            raise TimeoutError("simulated network timeout")
        result, events, _ = self.run_graph(["PASS"], caller=fail)
        self.assertEqual(events, [])
        self.assertTrue(result["session"]["converged"])
        self.assertIn("final_metrics", result)

    def test_missing_dependency_has_install_hint_without_fallback(self):
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-S", "-c", "import rtlcarbon.langgraph_agent"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=20,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("requires the official LangGraph", proc.stderr)
        self.assertIn("pip install -r requirements.txt", proc.stderr)

    def test_invalid_round_budget_is_rejected_before_execution(self):
        graph = agent.build_rtl_optimization_graph(lambda p: ("", 0, 0, 0), log_fn=lambda m: None)
        with self.assertRaisesRegex(ValueError, "at least 1"):
            agent.invoke_rtl_optimization_graph(graph, {"max_rounds": 0})


if __name__ == "__main__":
    unittest.main()
