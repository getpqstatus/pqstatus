import java.security.*;

public class MlDsa {
  public static void main(String[] a) throws Exception {
    System.out.println("PQSTATUS:DETAIL java=" + System.getProperty("java.runtime.version"));
    KeyPair kp;
    try { kp = KeyPairGenerator.getInstance("ML-DSA-65").generateKeyPair(); }
    catch (NoSuchAlgorithmException e) { System.out.println("PQSTATUS:UNSUPPORTED " + e.getMessage()); return; }
    Signature s = Signature.getInstance("ML-DSA");
    s.initSign(kp.getPrivate()); s.update("pqstatus".getBytes()); byte[] sig = s.sign();
    s.initVerify(kp.getPublic()); s.update("pqstatus".getBytes());
    if (!s.verify(sig)) throw new RuntimeException("verify failed");
    // No seeded key generation in the JCA API, so the FIPS 204 size instead of a KAT.
    if (sig.length != 3309) throw new RuntimeException("signature size " + sig.length);
    System.out.println("PQSTATUS:DETAIL conformance=round-trip+fips-size");
    System.out.println("PQSTATUS:SUPPORTED");
  }
}
