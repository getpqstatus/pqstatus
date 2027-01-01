// Reflection-based so ONE build runs on every runtime (8.0+) and reports what that
// runtime really offers: missing type, IsSupported=false (platform crypto lacks it), or working.
using System;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;

static class P
{
    static readonly Assembly Asm = typeof(RSA).Assembly;
    static string Hex(byte[] b) => Convert.ToHexString(SHA256.HashData(b)).ToLowerInvariant();
    static object Alg(string type, string prop) => Asm.GetType("System.Security.Cryptography." + type).GetProperty(prop).GetValue(null);
    static object Call(object target, Type t, string name, params object[] args)
    {
        var m = t.GetMethods(BindingFlags.Public | BindingFlags.Static | BindingFlags.Instance)
            .First(m => m.Name == name && m.GetParameters().Length == args.Length
                && m.GetParameters().Zip(args, (p, a) => a == null ? !p.ParameterType.IsValueType || p.ParameterType.IsByRef
                    : (p.ParameterType.IsByRef ? p.ParameterType.GetElementType() : p.ParameterType).IsInstanceOfType(a)).All(x => x));
        var r = m.Invoke(target, args);
        for (int i = 0; i < args.Length; i++) Out[i] = args[i];
        return r;
    }
    static readonly object[] Out = new object[8];

    static int Main(string[] a)
    {
        Console.WriteLine("PQSTATUS:DETAIL runtime=" + System.Runtime.InteropServices.RuntimeInformation.FrameworkDescription);
        try { Console.WriteLine("PQSTATUS:DETAIL openssl=0x" + SafeEvpPKeyHandle.OpenSslVersion.ToString("x")); } catch { }
        string tn = a[0] switch { "ml-kem" => "MLKem", "ml-dsa" => "MLDsa", _ => "SlhDsa" };
        var t = Asm.GetType("System.Security.Cryptography." + tn);
        if (t == null) { Console.WriteLine($"PQSTATUS:UNSUPPORTED no System.Security.Cryptography.{tn} in this runtime"); return 0; }
        if (!(bool)t.GetProperty("IsSupported").GetValue(null))
        { Console.WriteLine($"PQSTATUS:UNSUPPORTED {tn}.IsSupported is false: the platform crypto library (OpenSSL) lacks it"); return 0; }
        var msg = System.Text.Encoding.UTF8.GetBytes("pqstatus");
        switch (a[0])
        {
            case "ml-kem":
            {
                var alg = Alg("MLKemAlgorithm", "MLKem768");
                var k = Call(null, t, "GenerateKey", alg);
                var args = new object[] { null, null };
                var enc = t.GetMethods().First(m => m.Name == "Encapsulate" && m.GetParameters().Length == 2 && m.GetParameters()[0].ParameterType == typeof(byte[]).MakeByRefType());
                enc.Invoke(k, args);
                var ss2 = (byte[])Call(k, t, "Decapsulate", (byte[])args[0]);
                if (((byte[])args[0]).Length != 1088 || !ss2.SequenceEqual((byte[])args[1])) throw new Exception("round trip failed");
                var kat = Call(null, t, "ImportPrivateSeed", alg, Enumerable.Range(0, 64).Select(i => (byte)i).ToArray());
                var h = Hex((byte[])Call(kat, t, "ExportEncapsulationKey"));
                if (h != "0b7934c83125c788995e2ba6bd761e33046b3e40571be53e023309a29f398cc9")
                { Console.WriteLine("PQSTATUS:UNSUPPORTED does not match the FIPS 203 final known-answer test"); return 0; }
                Console.WriteLine("PQSTATUS:DETAIL conformance=FIPS 203 known-answer test");
                break;
            }
            case "ml-dsa":
            {
                var alg = Alg("MLDsaAlgorithm", "MLDsa65");
                var k = Call(null, t, "GenerateKey", alg);
                var sig = (byte[])Call(k, t, "SignData", msg, null);
                if (sig.Length != 3309 || !(bool)Call(k, t, "VerifyData", msg, sig, null)) throw new Exception("round trip failed");
                var kat = Call(null, t, "ImportMLDsaPrivateSeed", alg, Enumerable.Range(0, 32).Select(i => (byte)i).ToArray());
                var h = Hex((byte[])Call(kat, t, "ExportMLDsaPublicKey"));
                if (h != "d666806e11cee19a7c989f7445f90dd419cf4d2d51db8c0fdb4c0f0a542238c9")
                { Console.WriteLine("PQSTATUS:UNSUPPORTED does not match the FIPS 204 final known-answer test"); return 0; }
                Console.WriteLine("PQSTATUS:DETAIL conformance=FIPS 204 known-answer test");
                break;
            }
            default:
            {
                var alg = Alg("SlhDsaAlgorithm", "SlhDsaSha2_128s");
                var k = Call(null, t, "GenerateKey", alg);
                var sig = (byte[])Call(k, t, "SignData", msg, null);
                if (sig.Length != 7856 || !(bool)Call(k, t, "VerifyData", msg, sig, null)) throw new Exception("round trip failed");
                Console.WriteLine("PQSTATUS:DETAIL conformance=sign/verify round trip (FIPS 205 sizes)");
                break;
            }
        }
        Console.WriteLine("PQSTATUS:SUPPORTED");
        return 0;
    }
}
