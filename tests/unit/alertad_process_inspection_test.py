"""Inspeção local de processos com Get-WinEvent falso; sem logs corporativos."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from xml.etree.ElementTree import Element,SubElement,tostring


def event(event_id,target='svc.test',domain='EXAMPLE',process=r'C:\Program Files\TestApp\agent.exe',pid='0x123'):
    root=Element('Event',xmlns='http://schemas.microsoft.com/win/2004/08/events/event')
    system=SubElement(root,'System')
    SubElement(system,'EventID').text=str(event_id)
    SubElement(system,'EventRecordID').text=str(100+event_id)
    SubElement(system,'TimeCreated',SystemTime='2026-11-26T12:30:00.0000000Z')
    SubElement(system,'Execution',ProcessID='9999')
    SubElement(system,'Computer').text='TEST-HOST'
    data=SubElement(root,'EventData')
    for name,value in dict(TargetUserName=target,TargetDomainName=domain,SubjectUserName='svc.test',
                           ProcessName=process,ProcessId=pid,TargetServerName='TEST-SERVER',
                           IpAddress='192.0.2.10',CommandLine='DO-NOT-PRINT-ARGUMENTS').items():
        SubElement(data,'Data',Name=name).text=value
    return tostring(root,encoding='unicode')


@unittest.skipUnless(os.name=='nt','PowerShell Windows necessário')
class ProcessInspectionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.script=Path(__file__).resolve().parents[2]/'scripts/inspect_alertad_process.ps1'
        self.shell=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'

    def run_mock(self,fixtures,extra='',failure=None):
        path=self.folder/'fixtures.json'
        path.write_text(json.dumps(fixtures),encoding='utf-8')
        quote=lambda s:"'"+str(s).replace("'","''")+"'"
        setup=f"$fixtures=Get-Content -LiteralPath {quote(path)} -Raw | ConvertFrom-Json\n"
        body="""
function Get-WinEvent {
    param($FilterHashtable,$MaxEvents,$ErrorAction)
    if ($FilterHashtable.LogName -notin @('Security','ForwardedEvents')) { throw 'unexpected log' }
    if ($FilterHashtable.StartTime.ToUniversalTime().Hour -ne 12) { throw 'wrong timezone' }
    foreach($text in @($fixtures | Select-Object -First $MaxEvents)) {
        $record=[PSCustomObject]@{Xml=[string]$text}
        $record | Add-Member -MemberType ScriptMethod -Name ToXml -Value { return $this.Xml }
        Write-Output $record
    }
}
"""
        if failure=='no_events':
            body="function Get-WinEvent { param($FilterHashtable,$MaxEvents,$ErrorAction) Write-Error 'fake' -ErrorId NoMatchingEventsFound -ErrorAction Stop }\n"
        elif failure=='denied':
            body="function Get-WinEvent { param($FilterHashtable,$MaxEvents,$ErrorAction) throw [UnauthorizedAccessException]::new('PRIVATE-ERROR') }\n"
        command=setup+body+f'& {quote(self.script)} -AccountName svc.test -AsJson '+extra
        return subprocess.run([str(self.shell),'-NoProfile','-Command',command],capture_output=True,timeout=30)

    def test_uses_eventdata_pid_and_target_account_not_system_execution_or_subject(self):
        result=self.run_mock([event(4648,target='different'),event(4648),event(4625,process='-',pid='0x0')])
        self.assertEqual(0,result.returncode,result.stderr.decode(errors='replace'))
        data=json.loads(result.stdout)
        self.assertEqual(2,data['Matched'])
        self.assertEqual(291,data['Records'][0]['HistoricalProcessId'])
        self.assertEqual(r'C:\Program Files\TestApp\agent.exe',data['Records'][0]['ProcessName'])
        self.assertIsNone(data['Records'][1]['ProcessName'])
        self.assertIsNone(data['Records'][1]['HistoricalProcessId'])
        self.assertNotIn('DO-NOT-PRINT-ARGUMENTS',result.stdout.decode())
        self.assertIn('not_authentication_result',data['Records'][0]['Evidence'])

    def test_domain_filter_and_malformed_xml_are_reported(self):
        result=self.run_mock([event(4648,domain='OTHER'),'<Event>',event(4648)],'-AccountDomain EXAMPLE')
        self.assertEqual(0,result.returncode,result.stderr.decode(errors='replace'))
        data=json.loads(result.stdout)
        self.assertEqual(1,data['Matched'])
        self.assertEqual(1,data['ParseErrors'])

    def test_scan_cap_is_applied_to_examined_events_and_marked_partial(self):
        result=self.run_mock([event(4648,target='different'),event(4648),event(4648)],'-MaxScan 2')
        self.assertEqual(0,result.returncode,result.stderr.decode(errors='replace'))
        data=json.loads(result.stdout)
        self.assertEqual(2,data['Scanned'])
        self.assertEqual(1,data['Matched'])
        self.assertTrue(data['ScanLimitReached'])

    def test_no_event_result_is_distinct_from_access_failure(self):
        result=self.run_mock([],failure='no_events')
        self.assertEqual(0,result.returncode,result.stderr.decode(errors='replace'))
        data=json.loads(result.stdout)
        self.assertTrue(data['NoMatchingEventIds'])
        self.assertEqual(0,data['Matched'])
        denied=self.run_mock([],failure='denied')
        self.assertNotEqual(0,denied.returncode)
        self.assertNotIn('PRIVATE-ERROR',denied.stderr.decode(errors='replace'))

    def test_missing_timezone_is_rejected(self):
        result=self.run_mock([],"-From '2026-11-26T09:00:00'")
        self.assertNotEqual(0,result.returncode)
        self.assertIn('fuso explicito',result.stderr.decode(errors='replace'))
