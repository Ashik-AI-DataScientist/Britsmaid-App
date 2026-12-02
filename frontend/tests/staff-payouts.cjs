/* global __dirname */
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const React=require('../node_modules/react'),ts=require('../node_modules/typescript');
const compile=file=>ts.transpileModule(fs.readFileSync(path.join(__dirname,'..',file),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.React,esModuleInterop:true}}).outputText;
let states=[],index=0,role='admin',tree,fail=true,posts=[],queries=[],routes=[],saved=0;
const hooks={...React,useState:value=>{const i=index++;if(!(i in states))states[i]=value;return[states[i],v=>states[i]=typeof v==='function'?v(states[i]):v];},useRef:value=>{const i=index++;if(!(i in states))states[i]={current:value};return states[i];}};
const workers=[{id:'c1',name:'Cleaner',role:'cleaner',property_ids:['p1']},{id:'s1',name:'Supervisor',role:'supervisor',property_ids:['p1']},{id:'other',name:'Wrong property',role:'cleaner',property_ids:['p2']},
 {id:'legacy',name:'Legacy no membership',role:'cleaner'}, {id:'null',name:'Null membership',role:'supervisor',property_ids:null}, {id:'string',name:'Invalid string membership',role:'cleaner',property_ids:'p1'}];
const task={id:'task1',property_id:'p1',assigned_to:'s1',status:'completed'};
const paid={id:'pay1',task_id:'task1',property_id:'p1',category:'cleaner',worker_id:'s1',worker_name:'Supervisor',state:'approved',status:'Part-paid',revision:2,amount:500.25,paid:100.10,outstanding:400.15,payments:[],history:[]};
const mockApi={get:async()=>paid,post:async(url,body)=>{posts.push({url,body});if(fail)throw new Error('Lost reply');return{...paid,revision:3,paid:300.2,outstanding:200.05};}};
const mocks={react:hooks,'react-native':Object.fromEntries(['ScrollView','View'].map(n=>[n,n])),
 '@tanstack/react-query':{useQuery:spec=>{queries.push(spec);const kind=spec.queryKey[0];return{data:kind==='properties'?[{id:'p1',name:'Villa'}]:kind==='manual-cleaning-bookings'?[{id:'b1',property_id:'p1',status:'confirmed',guest_name:'Guest',check_in:'2026-12-01',check_out:'2026-12-04'}]:workers,isLoading:false,isError:false,refetch:()=>{}};},useQueryClient:()=>({invalidateQueries:()=>{}})},
 'expo-router':{useRouter:()=>({replace:url=>routes.push(url),push:url=>routes.push(url)})},
 'react-native-safe-area-context':{useSafeAreaInsets:()=>({bottom:20})},
 '@/src/api':{api:mockApi},'@/src/auth':{useAuth:()=>({user:{role}})},
 '@/src/ui':{...Object.fromEntries(['Button','Card','Chip','ErrorState','Header','Input','Loading','Segmented','Txt'].map(n=>[n,n])),useToast:()=>()=>{}},
 '@/src/theme':{spacing:{sm:8,md:16,lg:20}},'@/src/format':{fmtDate:s=>s,todayISO:()=> '2026-12-02'}};
function load(file){const scope={exports:{},require:n=>{assert(n in mocks,n);return mocks[n];}};vm.runInNewContext(compile(file),scope);return scope.exports;}
const pay=load('src/components/StaffPayCard.tsx');mocks['@/src/components/StaffPayCard']=pay;
const New=load('app/cleaning/new.tsx').default;
function nodes(root=tree){let all=[];const walk=n=>{if(!n||typeof n!=='object')return;all.push(n);React.Children.toArray(n.props?.children).forEach(walk);};walk(root);return all;}
const button=title=>nodes().find(n=>n.type==='Button'&&n.props.title===title);
const input=label=>nodes().find(n=>n.type==='Input'&&n.props.label===label);
const chip=label=>nodes().find(n=>n.type==='Chip'&&n.props.label===label);
const renderPay=props=>{index=0;queries=[];tree=pay.StaffPayCard(props);};
const renderNew=()=>{index=0;queries=[];tree=New();};
const reset=()=>{states=[];index=0;posts=[];routes=[];queries=[];};
(async()=>{
 reset();role='owner';renderPay({task,category:'cleaner'});assert.equal(tree,null);assert.equal(queries[0].enabled,false);
 role='admin';reset();renderPay({task,category:'cleaner'});
 assert(chip('Supervisor (supervisor)'));assert(!chip('Cleaner (cleaner)'));assert(!chip('Wrong property (cleaner)'));
 assert(!chip('Legacy no membership (cleaner)'));assert(!chip('Null membership (supervisor)'));assert(!chip('Invalid string membership (cleaner)'));
 assert(button('Save agreed pay').props.disabled);
 reset();renderPay({task,category:'supervisor'});assert(chip('Supervisor (supervisor)'));assert(!chip('Cleaner (cleaner)'));
 reset();renderPay({initial:paid,category:'cleaner',onSaved:()=>saved++});
 input('Description / correction reason').props.onChangeText('Bank payment');input('Payment amount ₹').props.onChangeText('200.10');renderPay({initial:paid,category:'cleaner',onSaved:()=>saved++});
 assert.equal(button('Record payment made').props.disabled,false);
 await button('Record payment made').props.onPress();renderPay({initial:paid,category:'cleaner',onSaved:()=>saved++});
 assert.equal(saved,0);fail=false;await button('Record payment made').props.onPress();assert.equal(posts.length,2);
 assert.equal(posts[0].body.request_key,posts[1].body.request_key);assert.equal(posts[1].body.amount,'200.10');assert.equal(posts[1].body.revision,2);assert.equal(saved,1);
 renderPay({initial:paid,category:'cleaner'});assert(JSON.stringify(tree).includes('300.20'));
 reset();renderNew();chip('Villa').props.onPress();renderNew();chip('Supervisor (supervisor)').props.onPress();renderNew();assert(!chip('Wrong property (cleaner)'));assert(button('Create cleaning job'));
 fail=true;await button('Create cleaning job').props.onPress();renderNew();fail=false;await button('Create cleaning job').props.onPress();
 const creations=posts.filter(p=>p.url==='/cleaning');assert.equal(creations.length,2);assert.equal(creations[0].body.request_key,creations[1].body.request_key);assert.equal(creations[1].body.assigned_to,'s1');assert.equal(creations[1].body.task_type,'in_stay');assert.equal(creations[1].body.linked_booking_id,null);
 assert(!creations[1].body.amount);assert.equal(routes.length,1);
 reset();role='owner';renderNew();assert.equal(tree.type,'ErrorState');assert(queries.every(q=>q.enabled===false));
 console.log('PASS staff pay screens: admin-only, property/role filters, exact paise, retry identity, independent job creation, supervisor assignment and safe form recovery');
})().catch(e=>{console.error(e);process.exitCode=1;});
