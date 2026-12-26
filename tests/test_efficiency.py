"""Cost and correctness regressions; no network or EDA processes are invoked."""
import io
import ast
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rtlcarbon import eda, efficiency, session, llm_client as client, verify
import test_langgraph_agent as graph_tests


def stream_events(finish='stop', done=True, usage=True):
    events = [
        {'choices':[{'delta':{'reasoning_content':'internal reasoning'},'index':0}]},
        {'choices':[{'delta':{'content':'module sample; endmodule'},'index':0}]},
        {'choices':[{'delta':{},'finish_reason':finish,'index':0}]},
    ]
    if usage:
        events.append({'choices':[], 'usage':{'prompt_tokens':300,'completion_tokens':700,
            'prompt_cache_hit_tokens':100,'completion_tokens_details':{'reasoning_tokens':600}}})
    data='\n'.join('data: '+json.dumps(e) for e in events)+'\n'
    if done:data+='data: [DONE]\n'
    return io.BytesIO(data.encode())


class ModelCostTests(unittest.TestCase):
    def stream(self, **kwargs):
        meta={}
        with patch.object(client.urllib.request,'urlopen',return_value=stream_events(**kwargs)) as urlopen:
            try:
                result=client._http_stream_openai('https://invalid.test',
                    {'max_tokens':1024,'messages':[{'content':'prompt'}]}, {}, 10, metadata=meta)
            except client.LLMRequestError as exc:
                self.assertEqual(urlopen.call_count,1)
                raise exc
        return result,meta

    def test_reasoning_and_cached_usage_are_not_lost(self):
        result,meta=self.stream()
        self.assertEqual(result[1:],(300,700))
        self.assertEqual(meta['reasoning_tokens'],600)
        self.assertEqual(meta['cached_prompt_tokens'],100)
        self.assertEqual(meta['usage_source'],'provider')

    def test_length_truncation_retains_billed_usage(self):
        with self.assertRaises(client.LLMRequestError) as raised:self.stream(finish='length')
        self.assertEqual(raised.exception.completion_tokens,700)

    def test_partial_stream_is_not_replayed_or_counted_as_free(self):
        with self.assertRaises(client.LLMRequestError) as raised:self.stream(done=False,usage=False)
        self.assertEqual(raised.exception.completion_tokens,1024)
        self.assertEqual(raised.exception.usage['usage_source'],'reserved_unknown')

    def test_pre_stream_transient_error_retries_and_avoids_fake_token_charge(self):
        import http.client
        # Transient pre-stream disconnect (0 SSE events) retries cleanly and succeeds
        meta={}
        with patch.object(client.time,'sleep'), \
             patch.object(client.urllib.request,'urlopen',side_effect=[http.client.RemoteDisconnected('drop'), stream_events()]) as urlopen:
            res=client._http_stream_openai('https://invalid.test',
                {'max_tokens':49152,'messages':[{'content':'prompt'}]}, {}, 30, max_wall_sec=30.0, metadata=meta)
            self.assertEqual(urlopen.call_count,2)
            self.assertEqual(res[1:],(300,700))
        # Persistent pre-stream HTTP 502 (0 SSE events) charges 0 fake tokens in BudgetedLLM
        caller=client.BudgetedLLM({'token_budget':75000,'max_tokens':3072,'thinking_max_tokens':49152,'adaptive_thinking':True,'base':'https://api.deepseek.com','key':'k','model':'m'})
        err502=client.urllib.error.HTTPError('https://invalid.test',502,'Bad Gateway',{},None)
        with patch.object(client.time,'sleep'), \
             patch.object(client.urllib.request,'urlopen',side_effect=[err502,err502,err502]) as urlopen:
            with self.assertRaises(client.LLMRequestError):
                caller('small',True)
            self.assertEqual(urlopen.call_count,3)
        self.assertEqual(caller.used_tokens,0)
        self.assertEqual(caller.last_call_info['usage_source'],'pre_stream_error')
        self.assertIn('502',caller.last_call_info['error'])

    def test_budget_stops_next_call_before_network(self):
        caller=client.BudgetedLLM({'token_budget':1600,'max_tokens':1000,'case_timeout':120})
        with patch.object(client,'call_standalone_llm',return_value=('NO_CHANGE',800,600,1)) as call:
            caller('small')
            with self.assertRaises(client.BudgetExhausted):caller('small')
            self.assertEqual(call.call_count,1)
            self.assertIsNone(caller.last_call_info)

    def test_reasoning_needs_explicit_opt_in_and_keeps_same_cap(self):
        caller=client.BudgetedLLM({'token_budget':20000,'max_tokens':65536})
        with patch.object(client,'call_standalone_llm',return_value=('source',50,100,1)) as call:
            caller('small',True)
            self.assertFalse(call.call_args.kwargs['enable_thinking'])
            self.assertEqual(call.call_args.args[1]['max_tokens'],4096)

    def test_failed_call_is_charged_to_budget(self):
        caller=client.BudgetedLLM({'token_budget':12000,'max_tokens':1000})
        with patch.object(client,'call_standalone_llm',side_effect=client.LLMRequestError('failure',300,1000,{'usage_source':'reserved_unknown'})):
            with self.assertRaises(client.LLMRequestError):caller('small')
        self.assertGreaterEqual(caller.used_tokens,1300)
        self.assertTrue(caller.last_call_info['failed'])

    def test_success_without_final_usage_reserves_request_allowance(self):
        caller=client.BudgetedLLM({'token_budget':12000,'max_tokens':1000})
        def no_usage(prompt,cfg,enable_thinking=False):
            cfg['_last_usage']={'usage_source':'estimated'}
            return 'NO_CHANGE',10,5,1
        with patch.object(client,'call_standalone_llm',side_effect=no_usage):
            _,pt,ct,_=caller('small')
        self.assertEqual(ct,1000)
        self.assertGreater(pt,256)
        self.assertEqual(caller.last_call_info['usage_source'],'reserved_unknown')

    def test_batch_allocator_shares_remaining_budget(self):
        cfg={'token_budget':12000}
        self.assertEqual(client.allocate_case_budget(cfg,64000,8)['token_budget'],8000)
        self.assertEqual(client.allocate_case_budget(cfg,100,2)['token_budget'],50)
        self.assertEqual(client.allocate_case_budget(cfg,0,1)['token_budget'],0)

    def test_adaptive_thinking_requires_opt_in_and_sufficient_headroom(self):
        caller=client.BudgetedLLM({'token_budget':75000,'max_tokens':3072,'thinking_max_tokens':49152,'adaptive_thinking':True})
        with patch.object(client,'call_standalone_llm',return_value=('source',500,300,1.0)) as call:
            # Fast round (thinking=False) stays off under 3072 cap
            caller('small',False)
            self.assertFalse(call.call_args.kwargs['enable_thinking'])
            self.assertEqual(call.call_args.args[1]['max_tokens'],3072)
            # Escalation round (thinking=True) with >=16384 headroom enables thinking with adequate cap
            caller('small',True)
            self.assertTrue(call.call_args.kwargs['enable_thinking'])
            self.assertEqual(call.call_args.args[1]['max_tokens'],49152)
            # Tight remaining budget (<16384 headroom) disables thinking to avoid truncation
            caller.used_tokens=62000
            caller('small',True)
            self.assertFalse(call.call_args.kwargs['enable_thinking'])
            self.assertEqual(call.call_args.args[1]['max_tokens'],3072)

    def test_graph_requests_adaptive_thinking_only_on_final_stuck_round(self):
        from rtlcarbon import langgraph_agent as agent
        def make_eval(limit):
            def _eval(state,**kwargs):
                r={'round':len(state['rounds'])+1,'equiv':'PASS','off_area':10.0,'off_ltp':3,'accepted':False,'reason':'tie'}
                state['rounds'].append(r)
                state['converged']=len(state['rounds'])>=limit
                return r
            return _eval
        fin=lambda s:{'agent_runtime':s['agent_runtime'],'best_round':s['best_round'],'baseline_official_area':10.0,
                      'optimized_official_area':10.0,'official_area_delta_pct':0.0,'baseline_official_ltp':3,
                      'optimized_official_ltp':3,'total_tokens':0,'total_runtime_sec':0}
        # max_rounds=4 stuck -> escalates once on R3, leaves R4 for fast repair/polish
        seen_4=[]
        sess_4={'top':'ex','baseline_profile':{'circuit_type':'combinational'},
                'baseline_ppa':{'official':{'area_um2':10.0,'ltp_depth':3}},
                'rounds':[],'best_round':0,'last_error_log':'','converged':False}
        with patch.object(agent,'init_session',return_value=sess_4), \
             patch.object(agent,'build_closed_loop_prompt',return_value='p'), \
             patch.object(agent,'evaluate_candidate_step',side_effect=make_eval(4)), \
             patch.object(agent,'finalize_case_report',side_effect=fin):
            def gen4(prompt,thinking=False):
                seen_4.append(thinking)
                return 'module ex; endmodule',10,10,0.01
            g4=agent.build_rtl_optimization_graph(gen4,log_fn=lambda m:None)
            agent.invoke_rtl_optimization_graph(g4,{'baseline_path':'u.v','outdir':'u','workdir':'u','max_rounds':4})
        self.assertEqual(seen_4,[False,False,True,False])
        # max_rounds=5 stuck -> R3 thinking #1, R4 fast polish, R5 thinking #2 backup
        seen_5=[]
        sess_5=dict(sess_4,rounds=[],best_round=0,converged=False)
        with patch.object(agent,'init_session',return_value=sess_5), \
             patch.object(agent,'build_closed_loop_prompt',return_value='p'), \
             patch.object(agent,'evaluate_candidate_step',side_effect=make_eval(5)), \
             patch.object(agent,'finalize_case_report',side_effect=fin):
            def gen5(prompt,thinking=False):
                seen_5.append(thinking)
                return 'module ex; endmodule',10,10,0.01
            g5=agent.build_rtl_optimization_graph(gen5,log_fn=lambda m:None)
            agent.invoke_rtl_optimization_graph(g5,{'baseline_path':'u.v','outdir':'u','workdir':'u','max_rounds':5})
        self.assertEqual(seen_5,[False,False,True,False,True])
        # When best_round > 0, escalation must NOT trigger on any round
        seen_won=[]
        sess_won=dict(sess_4,rounds=[],best_round=1,converged=False)
        with patch.object(agent,'init_session',return_value=sess_won), \
             patch.object(agent,'build_closed_loop_prompt',return_value='p'), \
             patch.object(agent,'evaluate_candidate_step',side_effect=make_eval(5)), \
             patch.object(agent,'finalize_case_report',side_effect=fin):
            def gen2(prompt,thinking=False):
                seen_won.append(thinking)
                return 'module ex; endmodule',10,10,0.01
            g2=agent.build_rtl_optimization_graph(gen2,log_fn=lambda m:None)
            agent.invoke_rtl_optimization_graph(g2,{'baseline_path':'u.v','outdir':'u','workdir':'u','max_rounds':5})
        self.assertEqual(seen_won,[False,False,False,False,False])
        # Heavy-mux sequential circuit with small (<15%) R1 model win triggers ONE R3 architectural thinking round
        seen_arch=[]
        sess_arch={
            'top':'ex','baseline_profile':{'circuit_type':'sequential','operators':{'$mux':40,'$dff':4},'reg_bits':20},
            'baseline_ppa':{'official':{'area_um2':100.0,'ltp_depth':16}},
            'best_ppa':{'official':{'area_um2':92.0,'ltp_depth':15}},
            'rounds':[],'best_round':1,'last_error_log':'','converged':False,
        }
        with patch.object(agent,'init_session',return_value=sess_arch), \
             patch.object(agent,'build_closed_loop_prompt',return_value='p'), \
             patch.object(agent,'evaluate_candidate_step',side_effect=make_eval(5)), \
             patch.object(agent,'finalize_case_report',side_effect=fin):
            def gen_arch(prompt,thinking=False):
                seen_arch.append(thinking)
                return 'module ex; endmodule',10,10,0.01
            ga=agent.build_rtl_optimization_graph(gen_arch,log_fn=lambda m:None)
            agent.invoke_rtl_optimization_graph(ga,{'baseline_path':'u.v','outdir':'u','workdir':'u','max_rounds':5})
        self.assertEqual(seen_arch,[False,False,True,False,False])
        # Single truncated thinking call on R3 must recover and continue to R4 instead of aborting
        seen_rec=[]
        sess_rec=dict(sess_4,rounds=[],best_round=0,converged=False)
        with patch.object(agent,'init_session',return_value=sess_rec), \
             patch.object(agent,'build_closed_loop_prompt',return_value='p'), \
             patch.object(agent,'evaluate_candidate_step',side_effect=make_eval(4)), \
             patch.object(agent,'finalize_case_report',side_effect=fin):
            def gen_rec(prompt,thinking=False):
                seen_rec.append(thinking)
                if len(seen_rec)==3:
                    raise client.LLMRequestError('Incomplete model response (finish_reason=length, done=True)',100,1000,{'usage_source':'provider'})
                return 'module ex; endmodule',10,10,0.01
            gr=agent.build_rtl_optimization_graph(gen_rec,log_fn=lambda m:None)
            agent.invoke_rtl_optimization_graph(gr,{'baseline_path':'u.v','outdir':'u','workdir':'u','max_rounds':4})
        self.assertEqual(seen_rec,[False,False,True,False])
        self.assertEqual(len(sess_rec['rounds']),4)

    def test_plan_prefix_before_json_and_local_major_win_early_stop(self):
        # Plan: scratchpad lines before JSON edits must parse cleanly
        state={'top':'sample','baseline_path':'unused','best_rtl_path':'unused','best_round':0}
        with patch.object(efficiency,'prompt_reference',return_value=('module sample(input a, b, output y);\nassign y = a & b;\nendmodule','optimize')):
            resp='Plan:\n- swap operands\n```json\n{"strategy":"swap","edits":[{"old":"a & b","new":"b & a"}]}\n```'
            out=efficiency.materialize_candidate(resp,state)
        self.assertIn('assign y = b & a;',out)
        # Mandatory LLM participation: R1 local structural win alone MUST NOT converge with 0 model calls
        s={'rounds':[{'round':1,'source':'local','equiv':'PASS','accepted':True}],'best_round':1,'best_score':26.69,
           'no_improve_streak':0,'converged':False,'baseline_ppa':{'official':{'area_um2':485.7}},'best_ppa':{'official':{'area_um2':388.36}}}
        session._update_convergence(s,max_rounds=4)
        self.assertFalse(s['converged'])
        # Once >=1 real model round runs, strong local win converges cleanly
        s['rounds'].append({'round':2,'source':'model','equiv':'PASS','accepted':False})
        s['no_improve_streak']=1
        session._update_convergence(s,max_rounds=4)
        self.assertTrue(s['converged'])
        self.assertIn('major PPA gain',s['convergence_reason'])


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.source='module sample(input a, input b, output y);\nassign y = a & b;\nendmodule\n'
        self.path=self.root/'source.v';self.path.write_text(self.source)
        ppa={'official':{'area_um2':10,'ltp_depth':3},'asic_full':{'area_um2':10,'ltp_depth':3}}
        self.state={'top':'sample','baseline_path':str(self.path),'best_rtl_path':str(self.path),
            'baseline_ppa':ppa,'best_ppa':ppa,'baseline_profile':{'operators':{}},'best_round':0,
            'workdir':str(self.root),'outdir':str(self.root),'rounds':[], 'seen_hashes':{},
            'total_prompt_tokens':0,'total_completion_tokens':0,'total_llm_calls':0,'total_llm_sec':0,
            'total_eda_sec':0,'no_improve_streak':0,'converged':False}

    def test_exact_edits_preserve_surrounding_source(self):
        response=json.dumps({'edits':[{'old':'a & b','new':'b & a'}]})
        self.assertIn('assign y = b & a;',efficiency.materialize_candidate(response,self.state))
        self.assertEqual(self.path.read_text(),self.source)

    def test_ambiguous_or_malformed_edits_fail_atomically(self):
        for edits in ([{'old':'a','new':'c'}],['invalid']):
            with self.assertRaises(ValueError):efficiency.materialize_candidate(json.dumps({'edits':edits}),self.state)
        self.assertEqual(self.path.read_text(),self.source)

    def test_compaction_preserves_strings_and_token_boundaries(self):
        source='wire/* note */a;\ninitial $display("http://host/*literal*/"); // comment\n'
        result=efficiency.compact_rtl(source)
        self.assertIn('wire a;',result)
        self.assertIn('http://host/*literal*/',result)
        self.assertNotIn('// comment',result)

    def test_near_miss_prompt_uses_one_editable_reference(self):
        self.state['near_miss']={'rtl':self.source+'//candidate','reason':'LTP worsened'}
        prompt=efficiency.compact_prompt(self.state)
        self.assertEqual(prompt.count('module sample('),1)
        self.assertIn('near-miss',prompt)

    def test_small_behavioral_failure_uses_golden_diff_without_duplicate_source(self):
        golden='module sample(input [31:0] a, input b, output [31:0] y);\n'
        golden+='\n'.join(f'wire n{i} = a[{i}] & b;' for i in range(32))
        golden+='\nassign y = a;\nendmodule'
        self.path.write_text(golden)
        self.state['last_failed_rtl']=golden.replace('assign y = a;','assign y = ~a;')
        self.state['last_error_log']='[Waveform Mismatch] output y'
        prompt=efficiency.compact_prompt(self.state)
        self.assertIn('Golden restoration diff',prompt)
        self.assertEqual(prompt.count('module sample('),1)
        self.assertIn('+assign y = a;',prompt)
        response='{"edits":[{"old":"assign y = ~a;","new":"assign y = a;"}]}'
        self.assertEqual(efficiency.materialize_candidate(response,self.state),efficiency.compact_rtl(golden))

    def test_bad_patch_avoids_eda_and_charges_model_usage(self):
        with patch.object(session,'resolve_toolchain',return_value=object()),patch.object(session,'verify_equivalence') as gate:
            result=session.evaluate_candidate_step(self.state,'{"edits":[{"old":"absent","new":"bad"}]}',prompt_tokens=50,completion_tokens=10)
        gate.assert_not_called()
        self.assertEqual(result['fail_stage'],'candidate_patch')
        self.assertEqual(self.state['total_prompt_tokens'],50)

    def test_cached_failure_retains_repair_context(self):
        self.state['seen_hashes'][session.normalize_rtl_for_hash(self.source)]={'verdict':'EQUIV_FAIL','round':1,'error_log':'known mismatch'}
        with patch.object(session,'resolve_toolchain',return_value=object()),patch.object(session,'verify_equivalence') as gate:
            result=session.evaluate_candidate_step(self.state,self.source)
        gate.assert_not_called()
        self.assertEqual(result['equiv'],'FAIL')
        self.assertEqual(self.state['last_error_log'],'known mismatch')

    def test_cache_is_content_addressed_and_not_an_acceptance_shortcut(self):
        self.state['best_round']=1
        with patch.object(efficiency,'PROJECT_ROOT',str(self.root)),patch.object(efficiency,'resolve_toolchain') as tool:
            efficiency.remember_candidate(self.state)
            rtl,strategy=efficiency.local_candidate(self.state)
            self.assertEqual(rtl,self.source)
            self.assertEqual(strategy,'revalidate_content_cache')
            tool.assert_not_called()
            old_key=efficiency.cache_path(self.state)
            self.path.write_text(self.source+'// changed baseline')
            self.assertNotEqual(old_key,efficiency.cache_path(self.state))

    def test_local_preopt_skips_parameter_elaboration(self):
        self.path.write_text('module sample #(parameter N=8)(); endmodule')
        with patch.object(efficiency,'resolve_toolchain') as tool:
            rtl,_=efficiency.local_candidate(self.state)
        tool.assert_not_called()
        self.assertEqual(rtl,'')

    def test_depth_only_gain_is_accepted_without_area_regression(self):
        ppa=self.state['baseline_ppa']
        cand={key:dict(value,ltp_depth=value['ltp_depth']-1) for key,value in ppa.items()}
        meets,best,score,_=session.check_candidate_acceptance(ppa,0,cand,True)
        self.assertTrue(meets and best)
        self.assertGreater(score,0)
        self.assertFalse(session.check_candidate_acceptance(ppa,0,ppa,True)[1])

    def test_hash_preserves_string_content(self):
        first='module a; initial $display("a  b // keep"); endmodule'
        second=first.replace('a  b','a b')
        self.assertNotEqual(session.normalize_rtl_for_hash(first),session.normalize_rtl_for_hash(second))

    def test_local_preopt_skips_explicit_unknowns(self):
        self.path.write_text("module sample(output y); assign y=1'bx; endmodule")
        with patch.object(efficiency,'resolve_toolchain') as tool:
            rtl,strategy=efficiency.local_candidate(self.state)
        tool.assert_not_called()
        self.assertEqual(strategy,'skip_explicit_unknown_behavior')
        self.assertEqual(rtl,'')

    def test_ltp_gates_remain_hard_constraints(self):
        ppa=self.state['baseline_ppa']
        candidate={'official':{'area_um2':5,'ltp_depth':4},'asic_full':{'area_um2':5,'ltp_depth':3}}
        self.assertFalse(session.check_candidate_acceptance(ppa,0,candidate,True)[0])
        candidate['official']['ltp_depth']=3;candidate['asic_full']['ltp_depth']=4
        self.assertFalse(session.check_candidate_acceptance(ppa,0,candidate,True)[0])
        # STA Longest Path Delay (ps) gate must also reject delay regression even when area/LTP improve
        ppa_sta={'official':{'area_um2':100,'ltp_depth':10},'asic_full':{'area_um2':100,'ltp_depth':10,'delay_ps':500.0}}
        cand_slow={'official':{'area_um2':80,'ltp_depth':8},'asic_full':{'area_um2':80,'ltp_depth':8,'delay_ps':550.0}}
        ok_s,_,_,rsn_s=session.check_candidate_acceptance(ppa_sta,0,cand_slow,True)
        self.assertFalse(ok_s)
        self.assertIn('Longest Path Delay worsened',rsn_s)
        cand_fast={'official':{'area_um2':80,'ltp_depth':8},'asic_full':{'area_um2':80,'ltp_depth':8,'delay_ps':420.0}}
        ok_f,best_f,sc_f,_=session.check_candidate_acceptance(ppa_sta,0,cand_fast,True)
        self.assertTrue(ok_f and best_f)
        self.assertGreater(sc_f,15.0)
        # _parse_stat_and_ltp extracts Delay = XXX.XX ps from ABC stime output
        log="ABC: WireLoad = \"none\"  Gates = 28  Area = 39.37  Delay = 169.35 ps  (42.9%)\nPrinting statistics.\n=== tiny ===\n   Chip area for module '\\tiny': 39.368000\nLongest topological path in tiny (length=4):\n"
        parsed=eda._parse_stat_and_ltp(log,'tiny')
        self.assertEqual(parsed['delay_ps'],169.35)

    def test_generated_yosys_netlist_keeps_clean_editable_reference(self):
        gen_path=self.root/'best_gen.v'
        gen_path.write_text('/* Generated by Yosys */\nmodule sample(input a, input b, output y);\nwire _00_; wire _01_;\nassign y = a & b;\nendmodule\n')
        self.state['best_rtl_path']=str(gen_path)
        self.state['best_round']=1
        ref,phase=efficiency.prompt_reference(self.state)
        self.assertEqual(phase,'optimize')
        self.assertNotIn('_00_',ref)
        prompt=efficiency.compact_prompt(self.state)
        self.assertIn('Local pre-opt already reached',prompt)
        self.assertNotIn('_00_',prompt)
        response=json.dumps({'edits':[{'old':'a & b','new':'b & a'}]})
        self.assertIn('assign y = b & a;',efficiency.materialize_candidate(response,self.state))

    def test_pipeline_live_state_prompt_forbids_deleting_delay_stages(self):
        self.state['baseline_profile']={'operators':{'$adff':8,'$add':3},'reg_bits':64,'dead_reg_bits':0,'pipe_chain_bits':32,'serial_carry_in_adds':1}
        prompt=efficiency.compact_prompt(self.state)
        self.assertIn('preserve cycle latency',prompt)
        self.assertIn('1 serial A+B+cin chains',prompt)
        self.assertNotIn('Inspect duplicate state and unread register bits',prompt)
        # Multi-stage pipelined carry-in adder triggers general Pre-Sum Pipeline Retiming hint
        self.state['baseline_profile']={'operators':{'$adff':16,'$add':7},'reg_bits':360,'dead_reg_bits':0,'pipe_chain_bits':288,'serial_carry_in_adds':3}
        prompt_retime=efficiency.compact_prompt(self.state)
        self.assertIn('Pre-Sum Pipeline Retiming',prompt_retime)
        self.assertIn('DFF_X1',prompt_retime)

    def test_coi_dead_reg_and_hierarchy_hints_grounded_in_profile(self):
        self.state['baseline_profile']={
            'operators':{'$mux':12,'$sub':2,'$lt':2},
            'reg_bits':16,'dead_reg_bits':7,'dead_regs':{'saved':7},
            'has_x_assign':True,'const_submod_insts':4,'compare_sub_pairs':True,
        }
        prompt=efficiency.compact_prompt(self.state)
        self.assertIn('Unread register bits (COI): saved(7b)',prompt)
        self.assertIn("explicit 'bx outputs",prompt)
        self.assertIn('4 submodule instances have constant-tied inputs',prompt)

    def test_local_cla_carry_in_rewrites_parameterized_unsigned_and_skips_signed(self):
        src=(
            'module p_add #(parameter W = 16) (input clk, input [W-1:0] a, b, input ci, output reg [W-1:0] s, output reg co);\n'
            'always @(posedge clk) {co, s} <= a + b + ci;\n'
            'endmodule\n'
        )
        self.path.write_text(src)
        self.state['top']='p_add'
        self.state['baseline_profile']={
            'serial_carry_in_adds':1,'signed_arith':False,'parameter_defaults':{'W':'00010000'},
            'net_widths':{'a':16,'b':16,'ci':1,'s':16,'co':1},
        }
        cand,tag=efficiency.local_cla_carry_in(self.state)
        self.assertEqual(tag,'local_cla_carry_in')
        self.assertIn('function [W:0] __rc_cla_fn_16;',cand)
        self.assertIn('__rc_cla_fn_16(a, b, ci)',cand)
        self.assertEqual(cand.count('module '),1)
        # Signed arithmetic must be skipped
        self.state['baseline_profile']['signed_arith']=True
        self.assertEqual(efficiency.local_cla_carry_in(self.state),('',''))
        # Procedural blocking-assigned operand must be skipped
        self.state['baseline_profile']['signed_arith']=False
        self.path.write_text(src.replace('always @(posedge clk) {co, s} <= a + b + ci;', 'always @(*) begin a = b; {co, s} <= a + b + ci; end'))
        self.assertEqual(efficiency.local_cla_carry_in(self.state),('',''))

    def test_hash_normalization_catches_operator_spacing_revert(self):
        a='module m; always @(posedge clk) b4_ff2<= b4_ff1; endmodule'
        b='module m; always @(posedge clk) b4_ff2 <= b4_ff1; endmodule'
        self.assertEqual(session.normalize_rtl_for_hash(a),session.normalize_rtl_for_hash(b))
        s1='module m; initial $display("x  <=  y"); endmodule'
        s2='module m; initial $display("x <= y"); endmodule'
        self.assertNotEqual(session.normalize_rtl_for_hash(s1),session.normalize_rtl_for_hash(s2))

    def test_zero_comb_cell_stat_parses_zero_area(self):
        log="Printing statistics.\n=== tiny ===\n   Number of cells: 4\n     4  -  $_DFF_P_\nLongest topological path in tiny (length=0):\n"
        parsed=eda._parse_stat_and_ltp(log,'tiny')
        self.assertEqual(parsed['area_um2'],0.0)
        self.assertEqual(parsed['ltp_depth'],0)

    def test_analyze_rtlil_structure_coi_and_serial_carry(self):
        mod={
            'ports':{'out':{'direction':'output','bits':[10]}},
            'netnames':{'reg_a':{'hide_name':0,'bits':[10,11]}},
            'cells':{
                'ff_live_dead':{
                    'type':'$dff','parameters':{},
                    'port_directions':{'CLK':'input','D':'input','Q':'output'},
                    'connections':{'CLK':[1],'D':[2,11],'Q':[10,11]},
                },
                'ff_pipe':{
                    'type':'$dff','parameters':{},
                    'port_directions':{'CLK':'input','D':'input','Q':'output'},
                    'connections':{'CLK':[1],'D':[10],'Q':[12]},
                },
                'add1':{
                    'type':'$add','parameters':{'A_SIGNED':0,'B_SIGNED':0},
                    'port_directions':{'A':'input','B':'input','Y':'output'},
                    'connections':{'A':[20,21,22,23,24,25,26,27],'B':[30,31,32,33,34,35,36,37],'Y':[40,41,42,43,44,45,46,47,48]},
                },
                'add2':{
                    'type':'$add','parameters':{'A_SIGNED':0,'B_SIGNED':0},
                    'port_directions':{'A':'input','B':'input','Y':'output'},
                    'connections':{'A':[40,41,42,43,44,45,46,47,48],'B':[50,'0','0','0','0','0','0','0','0'],'Y':[60,61,62,63,64,65,66,67,68]},
                },
                'sub_u':{
                    'type':'child_mux','parameters':{},
                    'port_directions':{'a':'input','b':'input','y':'output'},
                    'connections':{'a':[20],'b':['0'],'y':[70]},
                },
            },
        }
        info=eda._analyze_rtlil_structure(mod,'top',{'top':mod,'child_mux':{'cells':{}}})
        self.assertEqual(info['dead_reg_bits'],2)  # bit 11 (self-hold) + bit 12 (unconnected)
        self.assertEqual(info['dead_regs'].get('reg_a'),1)
        self.assertEqual(info['pipe_chain_bits'],1)
        self.assertEqual(info['serial_carry_in_adds'],1)
        self.assertEqual(info['const_submod_insts'],1)

    def test_prefix_cache_stability_across_phases(self):
        # System prompt must span multiple 64-token DeepSeek cache blocks
        self.assertGreaterEqual(session.estimate_tokens(client.SYSTEM_PROMPT),180)
        long_rtl='module sample(input [15:0] a, b, output reg [15:0] y);\n'
        long_rtl+='\n'.join(f'wire w{i} = a[{i}] ^ b[{i}];' for i in range(16))
        long_rtl+='\nalways @(a, b) y = a + b;\nendmodule\n'
        self.path.write_text(long_rtl)
        self.state['baseline_profile']={'circuit_type':'combinational','operators':{'$add':1}}
        p_opt=efficiency.compact_prompt(self.state)
        self.state['last_failed_rtl']=long_rtl.replace('y = a + b;','y = a - b;')
        self.state['last_error_log']="[Waveform Mismatch] Port `y`[15:0] mismatch at t=0: gold=16'b0000 vs opt=16'b0xxxx"
        p_rep=efficiency.compact_prompt(self.state)
        # Common prefix must include the full static header + unchanged top RTL lines
        common=0
        for c1,c2 in zip(p_opt,p_rep):
            if c1!=c2:
                break
            common+=1
        self.assertGreater(common,p_opt.index('always @(a, b)'))
        self.assertIn('always @(*)',p_rep)

    def test_noop_json_edit_is_rejected(self):
        resp=json.dumps({'strategy':'noop','edits':[{'old':'assign y = a & b;','new':'assign y = a & b;'}]})
        with self.assertRaisesRegex(ValueError,'No-op'):
            efficiency.materialize_candidate(resp,self.state)

    def test_budget_allows_repair_round_under_8000_cap(self):
        caller=client.BudgetedLLM({'token_budget':8000,'max_tokens':3072,'case_timeout':120})
        caller.used_tokens=3473
        repair_prompt='x'*4300
        with patch.object(client,'call_standalone_llm',return_value=('NO_CHANGE',1400,200,1.0)) as call:
            caller(repair_prompt)
            self.assertEqual(call.call_count,1)

    def test_local_zero_gain_round_does_not_trigger_three_round_stop(self):
        self.state['rounds']=[
            {'round':1,'source':'local','equiv':'PASS','accepted':False},
            {'round':2,'source':'model','equiv':'PASS','accepted':False},
            {'round':3,'source':'model','equiv':'CACHED','accepted':False,'cached_from_round':2},
        ]
        session._update_convergence(self.state,max_rounds=5)
        self.assertFalse(self.state['converged'])
        # Fresh near-miss on R3 must NEVER trigger early-stop (protects R4 Reg2Reg polish)
        self.state['rounds']=[
            {'round':1,'source':'model','equiv':'PASS','accepted':False},
            {'round':2,'source':'model','equiv':'PASS','accepted':False},
            {'round':3,'source':'model','equiv':'PASS','accepted':False},
        ]
        self.state['near_miss']={'round':3,'rtl':self.source,'off_area':5.0,'off_ltp':3,'asic_ltp':5,'reason':'ASIC LTP'}
        session._update_convergence(self.state,max_rounds=4)
        self.assertFalse(self.state['converged'])
        # Four stagnant equivalent model rounds with no fresh near-miss & past escalation_limit stop cleanly
        self.state['near_miss']=None
        self.state['rounds'].extend([
            {'round':4,'source':'model','equiv':'PASS','accepted':False},
            {'round':5,'source':'model','equiv':'PASS','accepted':False},
        ])
        session._update_convergence(self.state,max_rounds=6)
        self.assertTrue(self.state['converged'])

    def test_repair_diagnoses_seq_x_and_near_miss_crit_path(self):
        seq_base='module s(input clk, Rst, output reg full);\nalways @(posedge clk) if (!Rst) full = 1\'b0;\nendmodule\n'
        self.path.write_text(seq_base)
        self.state['baseline_profile']={'circuit_type':'sequential','operators':{'$dff':1},'reg_bits':1}
        self.state['last_failed_rtl']='module s(input clk, Rst, output reg full);\nwire cond = !Rst;\nalways @(posedge clk) if (Rst) full = 1\'b0;\nendmodule\n'
        self.state['last_error_log']="[Waveform Mismatch]\nPort `full` mismatch at t=5: gold=1'bx vs opt=1'b0"
        p_seq=efficiency.compact_prompt(self.state)
        self.assertIn('left unreset',p_seq)
        self.assertIn('external continuous wires',p_seq)
        self.state['last_error_log']=''
        self.state['last_failed_rtl']=''
        self.state['near_miss']={'rtl':seq_base,'reason':'Official LTP worsened (4 > 3)','crit_path':'ctrl[2] -> out[7]'}
        p_nm=efficiency.compact_prompt(self.state)
        self.assertIn('Critical path: ctrl[2] -> out[7]',p_nm)
        # ASIC Reg2Reg LTP near-miss surfaces ASIC critical path & shift-register/pre-register guidance
        self.state['near_miss']={
            'rtl':seq_base,'reason':'Full-ASIC Reg2Reg LTP worsened (9 > 7)',
            'off_ltp':3,'asic_ltp':9,'crit_path':'a -> b','asic_crit_path':'EN -> mem_addr[2]',
        }
        p_asic=efficiency.compact_prompt(self.state)
        self.assertIn('ASIC Reg2Reg critical path: EN -> mem_addr[2]',p_asic)
        self.assertIn('shift-register staging',p_asic)
        # Sequential Official LTP worsened while Reg2Reg passed -> guides non-blocking <= & compact binary counters
        self.state['near_miss']={
            'rtl':seq_base,'reason':'Official LTP worsened (20 > 3)',
            'off_ltp':20,'asic_ltp':2,'crit_path':'clk -> q',
        }
        p_seq_off=efficiency.compact_prompt(self.state)
        self.assertIn('Sequential Official LTP worsened',p_seq_off)
        self.assertIn("non-blocking '<='",p_seq_off)

    def test_wide_inc_cascaded_sub_and_const_submod_guards(self):
        # RTLIL detection of wide +1b incrementer ($add W>=12, 1b)
        mod={
            'ports':{'y':{'direction':'output','bits':list(range(10,34))}},
            'netnames':{},
            'cells':{
                'inc1':{
                    'type':'$add','parameters':{'A_SIGNED':0,'B_SIGNED':0},
                    'port_directions':{'A':'input','B':'input','Y':'output'},
                    'connections':{'A':list(range(100,124)),'B':[200],'Y':list(range(10,34))},
                },
            },
        }
        info=eda._analyze_rtlil_structure(mod,'top',{'top':mod})
        self.assertEqual(info['wide_inc_1bit'],1)
        # Prompt hints for wide_inc_1bit, cascaded compare+sub, and heavy sequential muxing
        self.state['baseline_profile']={'operators':{'$add':1},'wide_inc_1bit':1}
        p_inc=efficiency.compact_prompt(self.state)
        self.assertIn('(* keep *)',p_inc)
        self.state['baseline_profile']={'operators':{'$sub':8,'$lt':8},'wide_sub_count':8,'compare_sub_pairs':True}
        p_sub=efficiency.compact_prompt(self.state)
        self.assertIn('4+4 Horner lookahead',p_sub)
        self.assertIn('(* keep *) wire ngt',p_sub)
        self.assertIn('FOLD the restoring mux',p_sub)
        self.state['baseline_profile']={'operators':{'$mux':28,'$dff':4},'reg_bits':20}
        p_mux=efficiency.compact_prompt(self.state)
        self.assertIn('Self-Saturating Gray-Coded Shift-Register LIFO',p_mux)
        self.assertIn('one-hot mutually-exclusive SOP',p_mux)
        # local_const_submod_opt skips safely when const_submod_insts==0 or parameterized top
        with patch.object(efficiency,'resolve_toolchain') as tool:
            self.state['baseline_profile']={'const_submod_insts':0}
            self.assertEqual(efficiency.local_const_submod_opt(self.state),('',''))
            self.state['baseline_profile']={'const_submod_insts':4,'parameter_defaults':{'N':'00001000'}}
            self.assertEqual(efficiency.local_const_submod_opt(self.state),('',''))
            tool.assert_not_called()
        # Mutually exclusive wide add+sub emits STA-aware parallel add/sub hint without conflicting Compare+subtract hint
        self.state['baseline_profile']={'operators':{'$add':4,'$sub':1,'$gt':2},'wide_add_count':4,'wide_sub_count':1,'compare_sub_pairs':True}
        p_as=efficiency.compact_prompt(self.state)
        self.assertIn("high-fanout mode gate",p_as)
        self.assertNotIn('Compare+subtract',p_as)
        # Compare+subtract waveform repair diagnoses strict < / > vs ~borrow, plus Yosys fn()[...] slice & Icarus automatic hang
        self.state['baseline_profile']={'operators':{'$sub':8,'$lt':8},'wide_sub_count':8,'compare_sub_pairs':True}
        self.state['last_failed_rtl']='module sample; function automatic [7:0] f(input [7:0] x); f=x; endfunction endmodule'
        self.state['last_error_log']="[Waveform Mismatch] output odd mismatch\nERROR: syntax error, unexpected '['\nvvp simulation timed out after 15.0s"
        p_rep_cmp=efficiency.compact_prompt(self.state)
        self.assertIn('strict inequality',p_rep_cmp)
        self.assertIn('bit-slicing a function return',p_rep_cmp)
        self.assertIn("plain 'function'",p_rep_cmp)
        # Compare+subtract near-miss LTP guidance recommends MAJ3 cin=0 + folded XOR-AND mux
        self.state['last_error_log']=''
        self.state['last_failed_rtl']=''
        self.state['near_miss']={'round':3,'rtl':self.source,'off_area':6.0,'off_ltp':8,'asic_ltp':8,'reason':'LTP'}
        p_nm_cmp=efficiency.compact_prompt(self.state)
        self.assertIn('MAJ3 cin=0',p_nm_cmp)
        # New upstream case/case1/rtl.v -> case/tb/case1_tb.v and hidden1/rtl.v -> tb/hidden1_tb.v resolution
        h_rtl = self.root / 'hidden1' / 'rtl.v'
        h_tb  = self.root / 'tb' / 'hidden1_tb.v'
        h_rtl.parent.mkdir(parents=True, exist_ok=True)
        h_tb.parent.mkdir(parents=True, exist_ok=True)
        h_rtl.write_text('module hidden_001; endmodule\n')
        h_tb.write_text('module tb; endmodule\n')
        self.assertEqual(verify.resolve_preset_tb(str(h_rtl), 'hidden_001'), str(h_tb))

    def test_worse_area_candidate_does_not_hijack_near_miss(self):
        self.state.update({'preset_tb':'','best_score':0.0})
        worse_ppa={'ok':True,'official':{'area_um2':12.0,'ltp_depth':2,'crit_path_endpoints':''},
                   'asic_full':{'area_um2':12.0,'ltp_depth':2,'crit_path_endpoints':''}}
        with patch.object(session,'resolve_toolchain',return_value=object()), \
             patch.object(session,'verify_equivalence',return_value={'ok':True,'suites':[],'formal':{'status':'PROVEN'},'opt_profile':{'serial_carry_in_adds':1}}), \
             patch.object(session,'synthesize_ppa',return_value=worse_ppa):
            rec=session.evaluate_candidate_step(self.state,'module sample(input a, input b, output y);\nassign y = b & a;\nendmodule\n')
        self.assertIsNone(self.state.get('near_miss'))
        self.assertIn('double-adder',rec['reason'])

    def test_two_failed_refinements_after_verified_win_converge(self):
        self.state['best_round']=1
        self.state['rounds']=[
            {'round':1,'source':'model','equiv':'PASS','accepted':True},
            {'round':2,'source':'model','equiv':'FAIL','accepted':False,'reason':'syntax'},
            {'round':3,'source':'model','equiv':'FAIL','accepted':False,'reason':'mismatch'},
        ]
        session._update_convergence(self.state,max_rounds=5)
        self.assertTrue(self.state['converged'])
        self.assertIn('after verified win',self.state['convergence_reason'])

    def test_comb_addsub_near_miss_guides_cla_block_and_const_submod_prefers_two_stages(self):
        self.state['baseline_ppa']={'official':{'area_um2':426.0,'ltp_depth':32},'asic_full':{'area_um2':426.0,'ltp_depth':32}}
        self.state['best_ppa']={'official':{'area_um2':389.0,'ltp_depth':23},'asic_full':{'area_um2':389.0,'ltp_depth':23}}
        self.state['best_round']=1
        self.state['baseline_profile']={'operators':{'$add':1,'$sub':2},'reg_bits':0,'wide_add_count':1,'wide_sub_count':2}
        self.state['near_miss']={
            'round':2,'rtl':self.source,'off_area':298.4,'off_ltp':33,'asic_area':298.4,'asic_ltp':33,
            'reason':'Official LTP worsened (33 > baseline 32)',
        }
        prompt=efficiency.compact_prompt(self.state)
        self.assertIn('Phase=near-miss',prompt)
        self.assertIn('only missed LTP by 1 level(s)',prompt)
        self.assertIn('MIDPOINT M=W/2 muxed-carry carry-select',prompt)
        self.assertIn('3 equal segments',prompt)
        # Constant-tied submodule hint warns against flattening all stages AND against u_core wrapper shell
        self.state['near_miss']=None
        self.state['baseline_profile']={'operators':{'$mux':1},'reg_bits':0,'const_submod_insts':7,'submodules':['mux2X1']}
        prompt2=efficiency.compact_prompt(self.state)
        self.assertIn('NEVER inline all stages into the top module',prompt2)
        self.assertIn('2 separate helper stage modules',prompt2)
        # Sequential counter+accumulator hint fires on small counter+accum flat designs (0 submodules)
        self.state['baseline_profile']={'operators':{'$add':2,'$eq':1},'reg_bits':13,'wide_add_count':1}
        prompt3=efficiency.compact_prompt(self.state)
        self.assertIn('single-module baseline (0 submodules)',prompt3)
        self.assertIn('reachable state invariant',prompt3)
        self.assertIn('DFFS Gray-Coded Counter + Negative-Polarity Split Half-Masked Accumulator',prompt3)
        # Sequential multi-negator/subtractor hint fires on multi-add+not flat designs (0 submodules)
        self.state['baseline_profile']={'operators':{'$add':6,'$not':6,'$mux':34},'reg_bits':47,'dead_reg_bits':14,'dead_regs':{'s':14}}
        prompt4=efficiency.compact_prompt(self.state)
        self.assertIn('Sequential multi-negator/subtractor datapath',prompt4)
        self.assertIn('cneg8',prompt4)
        self.assertIn('AOI222_X1',prompt4)
        self.assertIn('NO submodules',prompt4)
        # Wide +1b incrementer hint recommends flat single-module positive AND3 + 8-bit skip cuts
        self.state['baseline_profile']={'operators':{'$add':1},'reg_bits':0,'wide_inc_1bit':True,'has_x_assign':True}
        prompt5=efficiency.compact_prompt(self.state)
        self.assertIn('ZERO-INV positive',prompt5)
        self.assertIn('NO submodules',prompt5)
        # Area-first guard: local win with high LTP score (>=12) but shallow Area (<15%) must NOT early-stop
        s_shallow={
            'rounds':[
                {'round':1,'source':'local','equiv':'PASS','accepted':True},
                {'round':2,'source':'model','equiv':'PASS','accepted':False},
            ],
            'best_round':1,'best_score':12.92,'no_improve_streak':1,'converged':False,
            'baseline_ppa':{'official':{'area_um2':44.688}},
            'best_ppa':{'official':{'area_um2':40.432}},
        }
        session._update_convergence(s_shallow,max_rounds=5)
        self.assertFalse(s_shallow['converged'])

    def test_verify_rejects_non_synthesizable_case_equality(self):
        gold=self.path.parent/'g_eqx.v'
        opt=self.path.parent/'o_eqx.v'
        gold.write_text('module m(input a, output y); assign y = a; endmodule\n')
        opt.write_text("module m(input a, output y); assign y = (a === 1'bx) ? 1'bx : a; endmodule\n")
        prof={'ok':True,'top':'m','ports':{'a':{'direction':'input','width':1},'y':{'direction':'output','width':1}},'parameter_defaults':{},'latch_bits':0}
        with patch.object(verify,'analyze_rtl',return_value=prof), patch.object(verify,'resolve_toolchain',return_value=object()):
            res=verify.verify_equivalence(str(gold),str(opt),top='m',gold_profile=prof)
        self.assertFalse(res['ok'])
        self.assertEqual(res['stage'],'non_synthesizable_op')
        # Single-module baseline MUST reject artificial submodule wrapping
        opt.write_text('module sub(input a, output y); assign y = a; endmodule\nmodule m(input a, output y); sub u(.a(a),.y(y)); endmodule\n')
        opt_sub_prof=dict(prof,submodules=['sub'],operators={'sub':1})
        with patch.object(verify,'analyze_rtl',return_value=opt_sub_prof), patch.object(verify,'resolve_toolchain',return_value=object()):
            res_sub=verify.verify_equivalence(str(gold),str(opt),top='m',gold_profile=dict(prof,submodules=[]))
        self.assertFalse(res_sub['ok'])
        self.assertEqual(res_sub['stage'],'submodule_wrapping')
        # Multi-module baseline MUST reject single-wrapper top shell (u_core) with 0 top primitives
        with patch.object(verify,'analyze_rtl',return_value=opt_sub_prof), patch.object(verify,'resolve_toolchain',return_value=object()):
            res_shell=verify.verify_equivalence(str(gold),str(opt),top='m',gold_profile=dict(prof,submodules=['mux2']))
        self.assertFalse(res_shell['ok'])
        self.assertEqual(res_shell['stage'],'single_wrapper_shell')

    def test_local_cla_carry_in_also_unifies_peer_zero_cin_stage(self):
        src=(
            'module pipe_add #(parameter W = 16) (input clk, input [W-1:0] a0, b0, a1, b1, output reg [W-1:0] s0, s1, output reg c0, c1);\n'
            'always @(posedge clk) begin\n'
            '  {c0, s0} <= a0 + b0;\n'
            '  {c1, s1} <= a1 + b1 + c0;\n'
            'end\n'
            'endmodule\n'
        )
        self.path.write_text(src)
        self.state['top']='pipe_add'
        self.state['baseline_profile']={
            'serial_carry_in_adds':1,'signed_arith':False,'parameter_defaults':{'W':'00010000'},
            'net_widths':{'a0':16,'b0':16,'a1':16,'b1':16,'s0':16,'s1':16,'c0':1,'c1':1},
        }
        cand,tag=efficiency.local_cla_carry_in(self.state)
        self.assertEqual(tag,'local_cla_carry_in')
        self.assertIn("__rc_cla_fn_16(a0, b0, 1'b0)",cand)
        self.assertIn("__rc_cla_fn_16(a1, b1, c0)",cand)
        self.assertEqual(cand.count('module '),1)

    def test_small_ltp_near_miss_skips_r3_thinking_breakthrough(self):
        from rtlcarbon import langgraph_agent
        thinking_flags=[]
        base_ppa={'official':{'area_um2':426.0,'ltp_depth':32},'asic_full':{'area_um2':426.0,'ltp_depth':32}}
        r1_ppa={'official':{'area_um2':389.0,'ltp_depth':23},'asic_full':{'area_um2':389.0,'ltp_depth':23}}
        r2_ppa={'official':{'area_um2':298.4,'ltp_depth':33},'asic_full':{'area_um2':298.4,'ltp_depth':33}}
        r3_ppa={'official':{'area_um2':308.0,'ltp_depth':30},'asic_full':{'area_um2':308.0,'ltp_depth':30}}
        ppas=[r1_ppa,r2_ppa,r3_ppa]
        def fake_caller(prompt,want_thinking=False):
            thinking_flags.append(want_thinking)
            idx=len(thinking_flags)
            return f"Strategy: r{idx}\n```verilog\nmodule sample(input a, input b, output y); assign y = a & b; // r{idx}\nendmodule\n```",100,50,0.1
        def fake_eval(state,candidate_rtl,strategy_summary='',max_rounds=5,source='model',**kw):
            r=len(state['rounds'])+1
            p=ppas[min(r-1,len(ppas)-1)]
            rec={'round':r,'source':source,'strategy':strategy_summary,'equiv':'PASS','off_area':p['official']['area_um2'],'off_ltp':p['official']['ltp_depth'],'accepted':(r!=2),'score':15.0 if r==1 else (25.0 if r==3 else -100.0),'reason':'ok'}
            if r==1:
                state['best_round']=1;state['best_ppa']=p;state['best_score']=15.0
            elif r==2:
                state['near_miss']={'round':2,'rtl':self.source,'off_area':p['official']['area_um2'],'off_ltp':p['official']['ltp_depth'],'asic_area':p['asic_full']['area_um2'],'asic_ltp':p['asic_full']['ltp_depth'],'reason':'LTP'}
            else:
                state['best_round']=3;state['best_ppa']=p;state['best_score']=25.0;state['near_miss']=None;state['converged']=True;state['convergence_reason']='win'
            state['rounds'].append(rec)
            return rec
        sess=dict(self.state)
        sess['baseline_ppa']=base_ppa;sess['best_ppa']=base_ppa;sess['baseline_profile']={'circuit_type':'combinational','operators':{'$add':1,'$sub':2},'reg_bits':0,'wide_add_count':1,'wide_sub_count':2}
        sess['total_prompt_tokens']=0;sess['total_completion_tokens']=0;sess['total_llm_calls']=0;sess['total_llm_sec']=0.0;sess['total_eda_sec']=0.0;sess['rounds']=[];sess['converged']=False;sess['near_miss']=None
        with patch.object(langgraph_agent,'init_session',return_value=sess), \
             patch.object(langgraph_agent,'evaluate_candidate_step',side_effect=fake_eval), \
             patch.object(langgraph_agent,'save_session'), \
             patch.object(langgraph_agent,'remember_candidate'), \
             patch.object(langgraph_agent,'finalize_case_report',return_value={
                 'best_round':3,'baseline_official_area':426.0,'optimized_official_area':308.0,
                 'official_area_delta_pct':-27.7,'baseline_official_ltp':32,'optimized_official_ltp':30,
                 'total_tokens':450,'total_runtime_sec':1.0,
             }):
            graph=langgraph_agent.build_rtl_optimization_graph(llm_caller=fake_caller,log_fn=lambda _:None)
            langgraph_agent.invoke_rtl_optimization_graph(graph,{
                'baseline_path':str(self.path),'top':'sample','outdir':str(self.root/'out'),
                'workdir':str(self.root/'work'),'case_name':'sample','preset_tb':'','max_rounds':5,
            })
        self.assertEqual(thinking_flags,[False,False,False])


class GateAndGraphTests(unittest.TestCase):
    def test_parameter_default_change_is_rejected_before_simulation(self):
        gold={'ok':True,'top':'sample','ports':{},'parameter_defaults':{'N':'00001000'}}
        candidate=dict(gold,parameter_defaults={'N':'00010000'})
        with patch.object(verify,'analyze_rtl',return_value=candidate):
            result=verify.verify_equivalence('gold','candidate',gold_profile=gold,toolchain=object())
        self.assertEqual(result['stage'],'parameter_interface')

    def test_explicit_unknown_output_must_be_preserved(self):
        ports={'y':{'direction':'output','width':1}}
        passed,_,_=verify.compare_waveforms({'y':[(5,'x'),(10,'1')]},{'y':[(5,'0'),(10,'1')]},ports,strict_demo_mode=False)
        self.assertFalse(passed)

    def test_callback_typeerror_does_not_double_call(self):
        calls=[]
        def fail(prompt):
            calls.append(prompt)
            raise TypeError('inside model callback')
        result,events,_=graph_tests.LangGraphExecutionTests().run_graph(['PASS'],caller=fail)
        self.assertEqual(len(calls),1)
        self.assertEqual(events,[])


class WorkflowAdapterTests(unittest.TestCase):
    def test_hosted_workflow_uses_budgeted_runner_for_each_case(self):
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in ('alpha','beta'):
                directory=root/'out'/name;directory.mkdir(parents=True)
                (directory/'metrics.json').write_text('{"total_tokens":300}')
            commands=[]
            async def spawn(*cmd,**kwargs):
                commands.append(cmd)
                process=type('Process',(),{})()
                process.returncode=0
                process.communicate=AsyncMock(return_value=(b'complete',b''))
                return process
            scope={'WORKSPACES':[tmp],'args':{'cases':[
                {'name':'alpha','baseline':'alpha.v'},{'name':'beta','baseline':'beta.v'}]},
                'phase':lambda message:None,'log':lambda message:None}
            code=compile(Path('workflows/rtl_opt_workflow.py').read_text(encoding='utf-8'),
                'rtl_opt_workflow.py','exec',flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
            config={'token_budget':1200,'batch_token_budget':1600,'max_tokens':3072,'case_timeout':120}
            with patch.object(asyncio,'create_subprocess_exec',side_effect=spawn), \
                 patch.object(client,'resolve_llm_config',return_value=config), \
                 patch('rtlcarbon.report.generate_batch_summary',return_value='summary'):
                asyncio.run(eval(code,scope))
            self.assertEqual(len(commands),2)
            self.assertTrue(all(cmd[3].endswith('run_flow.py') for cmd in commands))
            self.assertEqual([int(cmd[cmd.index('--token-budget')+1]) for cmd in commands],[800,1200])


class LinuxCompatibilityTests(unittest.TestCase):
    def test_shell_scripts_are_lf_only_no_bom_and_utf8_safe(self):
        for name in ('run_demo.sh', 'setup_linux.sh'):
            raw = Path(name).read_bytes()
            self.assertFalse(raw.startswith(b'\xef\xbb\xbf'), f'{name} must not have UTF-8 BOM')
            self.assertNotIn(b'\r\n', raw, f'{name} must use Unix LF line endings')
            text = raw.decode('utf-8')
            self.assertTrue(text.startswith('#!/usr/bin/env bash\n'), f'{name} must use bash shebang')
            self.assertIn('PYTHONUTF8=1', text)

    def test_requirements_is_cross_platform_for_linux_python(self):
        req = Path('requirements.txt').read_text(encoding='utf-8')
        self.assertIn('langgraph>=0.2.0', req)
        self.assertNotIn('-c requirements.lock.txt', req)

    def test_resolve_toolchain_expands_vars_and_finds_sibling_tools(self):
        import os
        from rtlcarbon import env as env_mod
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / 'suite' / 'bin'
            share_dir = root / 'suite' / 'share'
            bin_dir.mkdir(parents=True)
            share_dir.mkdir(parents=True)
            ext = '.exe' if os.name == 'nt' else ''
            yosys_p = bin_dir / f'yosys{ext}'
            iv_p = bin_dir / f'iverilog{ext}'
            vvp_p = bin_dir / f'vvp{ext}'
            lib_p = share_dir / 'NangateOpenCellLibrary_typical.lib'
            for p in (yosys_p, iv_p, vvp_p, lib_p):
                p.write_text('stub\n', encoding='utf-8')
            tools_env = root / 'tools.env'
            tools_env.write_text(
                f'YOSYS_BIN=$FAKE_SUITE/bin/yosys{ext}\n'
                f'LIB_FILE=$FAKE_SUITE/share/NangateOpenCellLibrary_typical.lib\n',
                encoding='utf-8',
            )
            with patch.dict(os.environ, {'FAKE_SUITE': str(root / 'suite')}, clear=False):
                tc = env_mod.resolve_toolchain(str(tools_env))
            self.assertTrue(Path(tc.yosys_bin).is_file())
            self.assertTrue(Path(tc.iverilog_bin).is_file())
            self.assertTrue(Path(tc.vvp_bin).is_file())
            self.assertTrue(Path(tc.lib_file).is_file())
            self.assertEqual(tc.env_vars.get('PYTHONUTF8'), '1')
            self.assertEqual(tc.env_vars.get('PYTHONIOENCODING'), 'utf-8')

    def test_posix_safe_path_noop_for_clean_paths(self):
        from rtlcarbon import env as env_mod
        clean = '/opt/edatools/NangateOpenCellLibrary_typical.lib'
        self.assertEqual(env_mod._ensure_posix_safe_path(clean), clean)


class AgentSystemUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_parse_vcd_resolves_dut_port_aliases_under_outer_tb_dumpvars(self):
        vcd_text = (
            "$scope module tb $end\n"
            "$var wire 8 ! tb_renamed_res [7:0] $end\n"
            "$scope module u_top $end\n"
            "$var wire 8 ! result[7:0] $end\n"
            "$upscope $end\n"
            "$upscope $end\n"
            "$enddefinitions $end\n"
            "#0\n"
            "b00001111 !\n"
            "#10\n"
            "b10100101 !\n"
        )
        vcd_path = self.root / 'alias.vcd'
        vcd_path.write_text(vcd_text, encoding='utf-8')
        parsed = verify.parse_vcd(str(vcd_path))
        self.assertIn('result', parsed)
        self.assertIn('tb_renamed_res', parsed)
        ok, _, err = verify.compare_waveforms(
            parsed, parsed, {'result': {'direction': 'output', 'width': 8}}, strict_demo_mode=True
        )
        self.assertTrue(ok, err)

    def test_declared_width_extractor_handles_interleaved_scalar_ports_and_wide_inc_skip(self):
        src = (
            "module inc_mod #(parameter DAT_WIDTH = 24) (\n"
            "  input wire [DAT_WIDTH-1:0] abs_value_i,\n"
            "  input wire sign_i,\n"
            "  input wire [2:0] rnd_mode_i,\n"
            "  output wire [DAT_WIDTH-1:0] abs_rounded_o\n"
            ");\n"
            "wire round_up = sign_i ? 1'b1 : 1'bx;\n"
            "assign abs_rounded_o = abs_value_i + round_up;\n"
            "endmodule\n"
        )
        p = self.root / 'inc.v'
        p.write_text(src, encoding='utf-8')
        widths = efficiency._extract_declared_width_exprs(efficiency.compact_rtl(src))
        self.assertEqual(widths.get('abs_value_i'), 'DAT_WIDTH')
        self.assertEqual(widths.get('rnd_mode_i'), '3')
        self.assertEqual(widths.get('abs_rounded_o'), 'DAT_WIDTH')

        state = {
            'top': 'inc_mod',
            'baseline_path': str(p),
            'baseline_profile': {
                'wide_inc_1bit': True,
                'signed_arith': False,
                'submodules': [],
                'has_x_assign': True,
                'parameter_defaults': {'DAT_WIDTH': '00011000'},
                'net_widths': {'abs_value_i': 24, 'sign_i': 1, 'rnd_mode_i': 3, 'abs_rounded_o': 24, 'round_up': 1},
            },
        }
        cand, tag = efficiency.local_wide_inc_skip(state)
        self.assertEqual(tag, 'local_wide_inc_skip')
        self.assertIn('DAT_WIDTH', cand)
        self.assertIn('_xg = round_up ^ round_up;', cand)
        self.assertTrue(efficiency.is_generated_netlist(cand))

    def test_or2_kill_cla_uses_k_in_carry_and_p_only_in_sum(self):
        fn_code = efficiency._build_inline_cla_fn('__rc_cla_fn_16', 'W', 16)
        self.assertIn('k = a | b;', fn_code)
        self.assertIn('G4[0] = g[3] | (k[3]', fn_code)
        self.assertIn('P4[0] = k[3] & k[2] & k[1] & k[0];', fn_code)
        self.assertIn('p ^ c', fn_code)

    def test_unmapped_cells_and_combinational_loops_are_rejected_and_power_ties_broken(self):
        lib_stub = (
            'library (stub) {\n'
            '  cell (INV_X1) {\n'
            '    cell_leakage_power : 14.0;\n'
            '    pin(A) { direction : input; capacitance : 1.7; timing() { related_pin : "A"; } }\n'
            '    pin(ZN) { direction : output; capacitance : 0.0; }\n'
            '  }\n'
            '  cell (DFF_X1) {\n'
            '    cell_leakage_power : 79.0;\n'
            '    pin(D) { direction : input; capacitance : 1.1; }\n'
            '    pin(CK) { direction : input; capacitance : 0.9; }\n'
            '    ff(IQ, IQN) { clocked_on : "CK"; next_state : "D"; }\n'
            '  }\n'
            '}\n'
        )
        lib_path = self.root / 'stub.lib'
        lib_path.write_text(lib_stub, encoding='utf-8')
        pwr_tbl = eda.load_liberty_power_table(str(lib_path))
        self.assertAlmostEqual(pwr_tbl['INV_X1'][0], 14.0)
        self.assertAlmostEqual(pwr_tbl['INV_X1'][1], 1.7)
        self.assertAlmostEqual(pwr_tbl['DFF_X1'][1], 2.0)

        stat_log = (
            "Warning: Detected loop in module top\n"
            "Printing statistics.\n=== top ===\n   Number of cells: 3\n"
            "     2   1.064   INV_X1\n"
            "     1   -       $mem_v2\n"
            "   Chip area for module '\\top': 1.064000\n"
            "Longest topological path in top (length=1):\n"
        )
        parsed = eda._parse_stat_and_ltp(stat_log, 'top', lib_power=pwr_tbl)
        self.assertEqual(parsed['unmapped_cells'], 1)
        self.assertEqual(parsed['loop_warnings'], 1)
        self.assertAlmostEqual(parsed['leakage_power_nw'], 28.0)
        self.assertAlmostEqual(parsed['switching_cap_ff'], 3.4)

        base_ppa = {
            'official': {'area_um2': 50.0, 'ltp_depth': 5, 'unmapped_cells': 0, 'loop_warnings': 0},
            'asic_full': {'area_um2': 50.0, 'ltp_depth': 5, 'delay_ps': 200.0, 'unmapped_cells': 0, 'loop_warnings': 0,
                          'leakage_power_nw': 500.0, 'switching_cap_ff': 60.0},
        }
        cand_unmapped = {
            'official': {'area_um2': 30.0, 'ltp_depth': 3, 'unmapped_cells': 0, 'loop_warnings': 0},
            'asic_full': {'area_um2': 30.0, 'ltp_depth': 3, 'delay_ps': 150.0, 'unmapped_cells': 1, 'loop_warnings': 0},
        }
        self.assertFalse(session.check_candidate_acceptance(base_ppa, 0.0, cand_unmapped, True)[0])
        cand_loop = {
            'official': {'area_um2': 30.0, 'ltp_depth': 3, 'unmapped_cells': 0, 'loop_warnings': 1},
            'asic_full': {'area_um2': 30.0, 'ltp_depth': 3, 'delay_ps': 150.0, 'unmapped_cells': 0, 'loop_warnings': 0},
        }
        self.assertFalse(session.check_candidate_acceptance(base_ppa, 0.0, cand_loop, True)[0])

        # Lower-power candidate wins tie-break at identical Area & Delay
        cand_hi_pwr = {
            'official': {'area_um2': 45.0, 'ltp_depth': 5},
            'asic_full': {'area_um2': 45.0, 'ltp_depth': 5, 'delay_ps': 190.0, 'leakage_power_nw': 500.0, 'switching_cap_ff': 60.0},
        }
        cand_lo_pwr = {
            'official': {'area_um2': 45.0, 'ltp_depth': 5},
            'asic_full': {'area_um2': 45.0, 'ltp_depth': 5, 'delay_ps': 190.0, 'leakage_power_nw': 400.0, 'switching_cap_ff': 45.0},
        }
        sc_hi, _ = session.compute_composite_score(base_ppa, cand_hi_pwr)
        sc_lo, deltas_lo = session.compute_composite_score(base_ppa, cand_lo_pwr)
        self.assertGreater(sc_lo, sc_hi)
        self.assertLess(deltas_lo['leakage_power_pct'], 0.0)

    def test_local_prescreen_skips_bad_ppa_falls_back_to_good_and_keeps_mandatory_model_round(self):
        from rtlcarbon import langgraph_agent as agent
        base_v = self.root / 'b.v'
        base_v.write_text('module m(input a, output y); assign y = a; endmodule\n', encoding='utf-8')
        base_ppa = {'ok': True, 'official': {'area_um2': 100.0, 'ltp_depth': 10},
                    'asic_full': {'area_um2': 100.0, 'ltp_depth': 10, 'delay_ps': 300.0}}
        bad_ppa = {'ok': True, 'official': {'area_um2': 110.0, 'ltp_depth': 11},
                   'asic_full': {'area_um2': 110.0, 'ltp_depth': 11, 'delay_ps': 340.0}}
        good_ppa = {'ok': True, 'official': {'area_um2': 90.0, 'ltp_depth': 9},
                    'asic_full': {'area_um2': 90.0, 'ltp_depth': 9, 'delay_ps': 270.0}}
        sess = {
            'case_name': 't', 'top': 'm', 'baseline_path': str(base_v), 'best_rtl_path': str(base_v),
            'outdir': str(self.root / 'out'), 'workdir': str(self.root / 'work'), 'preset_tb': '',
            'baseline_profile': {'circuit_type': 'combinational', 'operators': {}},
            'baseline_ppa': base_ppa, 'best_ppa': base_ppa, 'best_profile': {},
            'best_score': 0.0, 'best_round': 0, 'converged': False, 'convergence_reason': '',
            'no_improve_streak': 0, 'total_prompt_tokens': 0, 'total_completion_tokens': 0,
            'total_llm_calls': 0, 'total_eda_sec': 0.0, 'total_llm_sec': 0.0,
            'seen_hashes': {}, 'rounds': [], 'last_failed_rtl': '', 'last_error_log': '', 'near_miss': None,
        }
        (self.root / 'out').mkdir(exist_ok=True)
        (self.root / 'work').mkdir(exist_ok=True)

        model_calls = []
        def caller(prompt, thinking=False):
            model_calls.append(prompt)
            return 'NO_CHANGE', 20, 5, 0.01
        caller.local_search = True

        def fake_iter(_s):
            yield 'module m(input a, output y); wire bad = a; assign y = bad; endmodule', 'bad_local'
            yield 'module m(input a, output y); wire good = a; assign y = good; endmodule', 'good_local'

        synth_seq = [bad_ppa, good_ppa]
        with patch.object(agent, 'init_session', return_value=sess), \
             patch.object(agent, 'iter_local_candidates', side_effect=fake_iter), \
             patch.object(agent, 'synthesize_ppa', side_effect=lambda *a, **k: synth_seq.pop(0)), \
             patch.object(session, 'verify_equivalence', return_value={'ok': True, 'suites': ['smart_auto'], 'formal': {'status': 'PROVEN'}, 'opt_profile': {}}) as v_mock:
            g = agent.build_rtl_optimization_graph(caller, log_fn=lambda _: None)
            res = agent.invoke_rtl_optimization_graph(g, {
                'baseline_path': str(base_v), 'outdir': str(self.root / 'out'),
                'workdir': str(self.root / 'work'), 'max_rounds': 1,
            })

        # bad_local was skipped at PPA pre-screen without calling verify_equivalence; good_local verified & won;
        # AND even with max_rounds=1, 1 real mandatory LLM call was still executed!
        self.assertEqual(v_mock.call_count, 1)
        self.assertEqual(len(model_calls), 1)
        self.assertEqual(res['final_metrics']['best_round'], 1)
        self.assertEqual(res['session']['local_candidate_status'], 'good_local')

    def test_sequential_full_asic_near_miss_is_retained_when_official_comb_area_grows(self):
        base_v = self.root / 'seq.v'
        base_v.write_text('module s(input clk, a, output reg y); always @(posedge clk) y <= a; endmodule\n', encoding='utf-8')
        base_ppa = {
            'official': {'area_um2': 485.0, 'ltp_depth': 68, 'crit_path_endpoints': 'a -> y'},
            'asic_full': {'area_um2': 2470.0, 'seq_area_um2': 1985.0, 'ltp_depth': 34, 'delay_ps': 659.0, 'crit_path_endpoints': 'a -> y'},
        }
        # Sequential retiming candidate reduces Full-ASIC Total Area by 20% (2470 -> 1970) while Official Comb Area rises (485 -> 575),
        # and slightly misses STA Delay (665 > 659) -> MUST be captured as a genuine near_miss!
        cand_ppa = {
            'ok': True,
            'official': {'area_um2': 575.0, 'ltp_depth': 38, 'crit_path_endpoints': 'a -> y'},
            'asic_full': {'area_um2': 1970.0, 'seq_area_um2': 1395.0, 'ltp_depth': 20, 'delay_ps': 665.0, 'crit_path_endpoints': 'a -> y'},
        }
        st = {
            'top': 's', 'baseline_path': str(base_v), 'best_rtl_path': str(base_v),
            'workdir': str(self.root), 'outdir': str(self.root), 'preset_tb': '',
            'baseline_ppa': base_ppa, 'best_ppa': base_ppa, 'baseline_profile': {'circuit_type': 'sequential', 'operators': {}},
            'best_profile': {}, 'best_round': 0, 'best_score': 0.0, 'rounds': [], 'seen_hashes': {},
            'total_prompt_tokens': 0, 'total_completion_tokens': 0, 'total_llm_calls': 0,
            'total_llm_sec': 0.0, 'total_eda_sec': 0.0, 'no_improve_streak': 0, 'converged': False,
        }
        with patch.object(session, 'resolve_toolchain', return_value=object()), \
             patch.object(session, 'verify_equivalence', return_value={'ok': True, 'suites': [], 'formal': {'status': 'PROVEN'}, 'opt_profile': {}}), \
             patch.object(session, 'synthesize_ppa', return_value=cand_ppa):
            rec = session.evaluate_candidate_step(st, 'module s(input clk, a, output reg y); wire w=a; always @(posedge clk) y<=w; endmodule')
        self.assertEqual(rec['source'], 'model')
        self.assertIsNotNone(st.get('near_miss'))
        self.assertEqual(st['near_miss']['asic_area'], 1970.0)

    def test_gold_vcd_simulation_cache_avoids_redundant_golden_runs_and_anthropic_sends_system_prompt(self):
        verify.clear_gold_sim_cache()
        gold_p = self.root / 'g.v'
        gold_p.write_text('module g(input a, output y); assign y = a; endmodule\n', encoding='utf-8')
        vcd_p = self.root / 'g.vcd'
        vcd_p.write_text('$var wire 1 ! y $end\n$enddefinitions $end\n#0\n0!\n', encoding='utf-8')
        with patch.object(verify, '_run_iverilog_sim', return_value=(True, str(vcd_p), '')) as sim_mock:
            r1 = verify._get_or_sim_gold_vcd('module tb; endmodule', str(gold_p), str(self.root), 'g', object())
            r2 = verify._get_or_sim_gold_vcd('module tb; endmodule', str(gold_p), str(self.root), 'g', object())
        self.assertEqual(sim_mock.call_count, 1)
        self.assertEqual(r1[1], r2[1])
        verify.clear_gold_sim_cache()

        captured = {}
        def fake_post(url, payload, headers, timeout):
            captured.update(payload)
            return {'content': [{'type': 'text', 'text': 'NO_CHANGE'}], 'usage': {'input_tokens': 120, 'output_tokens': 5}}
        with patch.object(client, '_http_post_json', side_effect=fake_post):
            txt, pt, ct, _ = client.call_standalone_llm(
                'opt prompt', {'protocol': 'anthropic', 'base': 'https://api.example.com/anthropic',
                               'key': 'sk-realkey123', 'model': 'm', 'temperature': 0.4}, enable_thinking=False
            )
        self.assertEqual(txt, 'NO_CHANGE')
        self.assertEqual(captured.get('system'), client.SYSTEM_PROMPT)
        self.assertAlmostEqual(captured.get('temperature'), 0.4)


if __name__=='__main__':unittest.main()
