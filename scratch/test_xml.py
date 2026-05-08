import xml.etree.ElementTree as ET
import xmlrpc.client

ONE_XMLRPC = 'http://localhost:2633/RPC2'
def one_client(): return xmlrpc.client.ServerProxy(ONE_XMLRPC)
def auth(): return "alice:password" # Placeholder, I'll need real credentials or use a mock

# Actually I can just look at the onevm show --xml output I got earlier.
xml_data = """
<VM>
  <ID>38</ID>
  <NAME>nn</NAME>
  <TEMPLATE>
    <DISK>
      <IMAGE><![CDATA[Alpine-3.19]]></IMAGE>
    </DISK>
  </TEMPLATE>
</VM>
"""
# Wait, the XML structure in OpenNebula is complex. 
# Let's check the real XML again.
