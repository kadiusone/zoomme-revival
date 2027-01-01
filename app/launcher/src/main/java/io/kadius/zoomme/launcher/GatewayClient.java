package io.kadius.zoomme.launcher;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.FileInputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URI;
import java.net.URLEncoder;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import org.json.JSONArray;
import org.json.JSONObject;

final class GatewayClient {
    private final String base, token;
    private final File cache;
    private static final String UUID="(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
    GatewayClient(String endpoint,String secret,File storage) throws Exception {
        URI u=new URI(endpoint.trim());
        if ((!"http".equals(u.getScheme())&&!"https".equals(u.getScheme()))||u.getHost()==null||u.getUserInfo()!=null||u.getQuery()!=null||u.getFragment()!=null)throw new IOException("Nieprawidłowy adres gateway");
        if(secret.length()<24)throw new IOException("Token jest za krótki");
        base=endpoint.trim().replaceAll("/+$", "");token=secret;
        byte[] hash=MessageDigest.getInstance("SHA-256").digest((base+"\n"+token).getBytes("UTF-8"));StringBuilder name=new StringBuilder();for(int i=0;i<12;i++)name.append(String.format(java.util.Locale.US,"%02x",hash[i]&255));
        cache=new File(storage,"immich-"+name);if(!cache.isDirectory()&&!cache.mkdirs())throw new IOException("Brak miejsca na cache");
    }
    private byte[] read(InputStream in,int max)throws IOException{try{ByteArrayOutputStream b=new ByteArrayOutputStream();byte[] chunk=new byte[8192];int n;while((n=in.read(chunk))!=-1){if(b.size()+n>max)throw new IOException("Za duży plik");b.write(chunk,0,n);}return b.toByteArray();}finally{in.close();}}
    private byte[] get(String path, int max) throws IOException {
        return get(path, max, false);
    }

    private byte[] get(String path, int max, boolean optional) throws IOException {
        HttpURLConnection connection = (HttpURLConnection) new URL(base + path).openConnection();
        try {
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(5000);
            connection.setReadTimeout(7000);
            connection.setRequestProperty("Authorization", "Bearer " + token);
            int code = connection.getResponseCode();
            if (optional && code == 404) return null;
            if (code != 200) throw new IOException("HTTP " + code);
            return read(connection.getInputStream(), max);
        } finally {
            connection.disconnect();
        }
    }

    private void save(File path,byte[] content)throws IOException{File temp=new File(path.getPath()+".tmp");FileOutputStream stream=new FileOutputStream(temp);try{stream.write(content);}finally{stream.close();}if(!temp.renameTo(path)){temp.delete();throw new IOException("Nie można zapisać cache");}}
    private ArrayList<String> parse(byte[] data)throws Exception{JSONArray a=new JSONObject(new String(data,"UTF-8")).getJSONArray("ids");ArrayList<String> result=new ArrayList<String>();for(int i=0;i<a.length();i++){String id=a.getString(i);if(id.matches(UUID)&&!result.contains(id))result.add(id);}return result;}
    ArrayList<String> refresh()throws Exception{byte[] data=get("/v1/photos",2097152);ArrayList<String> ids=parse(data);save(new File(cache,"manifest.json"),data);File[] files=cache.listFiles();if(files!=null)for(File f:files){String n=f.getName();if(n.endsWith(".img")&&!ids.contains(n.substring(0,n.length()-4)))f.delete();}return ids;}
    ArrayList<String> offline(){try{File f=new File(cache,"manifest.json");ArrayList<String> ids=parse(read(new FileInputStream(f),2097152));ArrayList<String> available=new ArrayList<String>();for(String id:ids)if(new File(cache,id+".img").isFile())available.add(id);return available;}catch(Exception ignored){return new ArrayList<String>();}}
    File photo(String id)throws Exception{if(!id.matches(UUID))throw new IOException("Invalid photo id");File f=new File(cache,id+".img");if(!f.isFile()){save(f,get("/v1/photo/"+id,8388608));}f.setLastModified(System.currentTimeMillis());trim(f);return f;}
    JSONArray homePanel() throws Exception {
        return new JSONArray(new String(get("/v1/home", 32768), "UTF-8"));
    }
    JSONArray homeDashboard() throws Exception {
        byte[] response = get("/v1/home/dashboard", 32768, true);
        return response == null ? null : new JSONArray(new String(response, "UTF-8"));
    }

    JSONObject homeViews() throws Exception {
        byte[] response = get("/v2/home/dashboard", 131072, true);
        return response == null ? null : new JSONObject(new String(response, "UTF-8"));
    }

    JSONObject homeHistory(String entity, int hours) throws Exception {
        String path = "/v2/home/history?entity=" + URLEncoder.encode(entity, "UTF-8") + "&hours=" + hours;
        return new JSONObject(new String(get(path, 32768), "UTF-8"));
    }

    String homeLight(String entity, String action) throws Exception {
        HttpURLConnection connection = (HttpURLConnection) new URL(base + "/v2/home/light").openConnection();
        try {
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(5000);
            connection.setReadTimeout(10000);
            connection.setRequestMethod("POST");
            connection.setRequestProperty("Authorization", "Bearer " + token);
            connection.setRequestProperty("Content-Type", "application/json");
            connection.setDoOutput(true);
            JSONObject request = new JSONObject().put("entity", entity).put("action", action);
            byte[] data = request.toString().getBytes("UTF-8");
            OutputStream output = connection.getOutputStream();
            try {
                output.write(data);
            } finally {
                output.close();
            }
            int code = connection.getResponseCode();
            if (code != 200) throw new IOException("HTTP " + code);
            return new JSONObject(new String(read(connection.getInputStream(), 1024), "UTF-8")).getString("value");
        } finally {
            connection.disconnect();
        }
    }

    byte[] managementSettings() throws IOException { return get("/v1/manage/settings", 32768); }
    byte[] managementRelease() throws IOException { return get("/v1/manage/release", 32768); }
    byte[] managementApk(String digest) throws IOException {
        return get("/v1/manage/apk/" + digest + ".apk", 4194304);
    }
    private void trim(File keep){File[] files=cache.listFiles();if(files==null)return;Arrays.sort(files,new Comparator<File>(){public int compare(File a,File b){return a.lastModified()<b.lastModified()?-1:a.lastModified()==b.lastModified()?0:1;}});long bytes=0;int count=0;for(File f:files)if(f.getName().endsWith(".img")){bytes+=f.length();count++;}for(File f:files){if(count<=60&&bytes<=67108864L)break;if(!f.equals(keep)&&f.getName().endsWith(".img")){long n=f.length();if(f.delete()){count--;bytes-=n;}}}}
}
