/* global __dirname */
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const React=require('../node_modules/react'),ts=require('../node_modules/typescript');
const compile=file=>ts.transpileModule(fs.readFileSync(path.join(__dirname,'..',file),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.React,esModuleInterop:true}}).outputText;
const formatScope={exports:{}};vm.runInNewContext(compile('src/format.ts'),formatScope);
let index=0,states=[],queries=[],urls=[],tree,mode='ready';
const hooks={...React,useState:value=>{const i=index++;if(!(i in states))states[i]=typeof value==='function'?value():value;return[states[i],next=>states[i]=typeof next==='function'?next(states[i]):next];}};
const mockData=month=>({month,rows:[],total_gross:265610.99,total_commission:34690,total_bookings:34,
  total_owner_payout:month==='2026-11'?1274:month==='2026-12'?735:-12000000.75,
  total_britsmaid_earnings:month==='2026-11'?300:month==='2026-12'?1550:98765432.12});
const fade={duration:()=>fade};
let width=390;
const mocks={react:hooks,'react-native':{...Object.fromEntries(['FlatList','Pressable','RefreshControl','ScrollView','View'].map(n=>[n,n])),useWindowDimensions:()=>({width})},
 'expo-router':{useRouter:()=>({push:()=>{}})},'@tanstack/react-query':{useQuery:spec=>{queries.push(spec);return{data:mode==='ready'?mockData(spec.queryKey[1]):undefined,isLoading:mode==='loading',isError:mode==='error',refetch:()=>{}};}},
 'react-native-safe-area-context':{useSafeAreaInsets:()=>({bottom:0,top:0})},'react-native-reanimated':{default:{View:'AnimatedView'},FadeIn:fade,LinearTransition:{}},
 '@/src/api':{api:{get:async url=>urls.push(url)}},'@/src/navigation':{usesNativeTabs:false},
 '@/src/ui':Object.fromEntries(['Badge','Button','Card','Empty','ErrorState','Icon','IconButton','Loading','Segmented','Txt'].map(n=>[n,n])),
 '@/src/theme':{spacing:{md:16,lg:20,xl:24,xs:4},radius:{},useTheme:()=>({colors:{}})},
 '@/src/format':{...formatScope.exports,thisMonth:()=> '2026-12'},'@/src/components/RevenueInsights':{RevenueInsights:'RevenueInsights'}};
const scope={exports:{},require:n=>{assert(n in mocks,n);return mocks[n];}};
vm.runInNewContext(compile('app/(admin)/finance.tsx')+'\nexports.TestOtaReport=OtaReport;',scope);
const render=()=>{index=0;queries=[];tree=scope.exports.TestOtaReport({bottom:0});};
function nodes(root=tree){let all=[];const walk=n=>{if(!n||typeof n!=='object')return;all.push(n);React.Children.toArray(n.props?.children).forEach(walk);};walk(root);return all;}
const byId=id=>nodes().find(n=>n.props?.testID===id);
const monthControls=()=>{const n=nodes().find(n=>typeof n.type==='function'&&n.type.name==='MonthStepper');return nodes(n.type(n.props));};
const step=id=>monthControls().find(n=>n.props?.testID===id).props.onPress();
(async()=>{
 render();assert.equal(queries[0].queryKey[1],'2026-12');await queries[0].queryFn();assert.equal(urls.at(-1),'/reports/ota?month=2026-12');
 assert(JSON.stringify(byId('ota-total-owner-payout')).includes('735'));
 assert(JSON.stringify(byId('ota-total-britsmaid-earnings')).includes('1,550'));
 step('month-prev');render();assert.equal(queries[0].queryKey[1],'2026-11');await queries[0].queryFn();assert.equal(urls.at(-1),'/reports/ota?month=2026-11');
 assert(JSON.stringify(byId('ota-total-owner-payout')).includes('1,274'));assert(JSON.stringify(byId('ota-total-britsmaid-earnings')).includes('300'));
 step('month-next');render();step('month-next');render();assert.equal(queries[0].queryKey[1],'2027-01');step('month-prev');render();assert.equal(queries[0].queryKey[1],'2026-12');
 for(width of [320,390,440,768]){render();assert.equal(byId('ota-gross-summary').props.style.flexDirection,width<400?'column':'row');
   assert(JSON.stringify(byId('ota-gross')).includes('2,65,610.99'));assert(JSON.stringify(byId('ota-commission')).includes('34,690.00'));assert(JSON.stringify(byId('ota-bookings')).includes('34'));
   assert(!nodes(byId('ota-gross-summary')).some(n=>n.props?.testID==='ota-bookings'));
   for(const id of ['ota-gross','ota-commission','ota-total-owner-payout','ota-total-britsmaid-earnings'])assert.equal(nodes(byId(id)).find(n=>n.props?.v==='mono').props.numberOfLines,undefined);
 }
 states[0]='2027-01';render();for(const id of ['ota-total-owner-payout','ota-total-britsmaid-earnings']){const card=byId(id);assert.equal(card.props.style.minWidth,0);}
 assert(JSON.stringify(byId('ota-total-owner-payout')).includes('-1,20,00,000.75'));
 for(mode of ['loading','error']){render();assert(!byId('ota-net-summary'));}
 console.log('PASS finance net summaries: current/previous month, year rollover, query keys/URLs, correct amounts, large/loss values, bounded cards and loading/error states');
})().catch(error=>{console.error(error);process.exitCode=1;});
