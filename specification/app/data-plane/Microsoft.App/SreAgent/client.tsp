import "./main.tsp";
import "@azure-tools/typespec-client-generator-core";

using Azure.ClientGenerator.Core;
using SreAgent;

// Thread clashes with System.Threading.Thread in generated C#. Rename the
// generated type only; the wire names don't change.
@@clientName(Thread, "AgentThread");
